#!/usr/bin/env python3
"""Unit and security regression tests for the gittyio.sessions Omarchy plugin."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_DIR))

import sessions  # noqa: E402


class TestValidationAndSanitization(unittest.TestCase):
    def test_valid_and_invalid_session_ids(self) -> None:
        self.assertEqual(sessions.validate_session_id("ca77f08b-d76a-4481-971e-59638e2f257e"), "ca77f08b-d76a-4481-971e-59638e2f257e")
        self.assertEqual(sessions.validate_session_id("abc_123.session"), "abc_123.session")
        self.assertEqual(sessions.validate_session_id("../etc/passwd"), "")
        self.assertEqual(sessions.validate_session_id("foo; rm -rf /"), "")
        self.assertEqual(sessions.validate_session_id("$(id)"), "")
        self.assertEqual(sessions.validate_session_id("-leading-dash"), "")
        self.assertEqual(sessions.validate_session_id("a" * 200), "")

    def test_window_address_validation(self) -> None:
        self.assertEqual(sessions.validate_window_addr("0x55f34b7a8ef0"), "0x55f34b7a8ef0")
        self.assertEqual(sessions.validate_window_addr("0x1; exec id"), "")
        self.assertEqual(sessions.validate_window_addr("not-hex"), "")

    def test_tag_normalization(self) -> None:
        self.assertEqual(sessions.normalize_tag("  OneDrive Sync! "), "onedrive-sync")
        self.assertEqual(sessions.normalize_tag("<img src=x>"), "img-srcx")
        self.assertEqual(sessions.normalize_tag("!!!"), "")
        self.assertLessEqual(len(sessions.normalize_tag("a" * 100)), 32)

    def test_sanitize_bounds_and_control_chars(self) -> None:
        dirty = "hello\x00\x07world\t\n  test"
        self.assertEqual(sessions.sanitize_text(dirty, 50), "helloworld test")
        self.assertTrue(sessions.sanitize_text("x" * 300, 40).endswith("…"))
        self.assertLessEqual(len(sessions.sanitize_text("x" * 300, 40)), 40)


class TestCollectorsAndMetadata(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.paths = {
            "home": root,
            "codex_dir": root / ".codex",
            "agy_dir": root / ".gemini" / "antigravity-cli",
            "claude_dir": root / ".claude",
            "meta_file": root / ".local" / "state" / "omarchy" / "gittyio-sessions.json",
        }
        (self.paths["agy_dir"]).mkdir(parents=True)
        (self.paths["claude_dir"] / "projects" / "-home-test-Work").mkdir(parents=True)
        (root / "Work").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _create_agy_db(self) -> None:
        db = self.paths["agy_dir"] / "conversation_summaries.db"
        con = sqlite3.connect(db)
        con.execute(
            """
            CREATE TABLE conversation_summaries (
                conversation_id text PRIMARY KEY,
                title text NOT NULL DEFAULT '',
                preview text NOT NULL DEFAULT '',
                step_count integer NOT NULL DEFAULT 0,
                last_modified_time datetime NOT NULL,
                workspace_uris text NOT NULL,
                status text NOT NULL DEFAULT '',
                parent_conversation_id text NOT NULL DEFAULT '',
                not_fully_idle numeric NOT NULL DEFAULT false,
                killed numeric NOT NULL DEFAULT false,
                last_user_input_time datetime NOT NULL
            )
            """
        )
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "agy-conv-1",
                "<img src=\"https://example.invalid/tracker\"> Real Title",
                "Check calendar",
                12,
                "2026-11-21 08:50:00.123456789+00:00",
                json.dumps([f"file://{self.paths['home'] / 'Work'}"]),
                "CASCADE_RUN_STATUS_IDLE",
                "",
                0,
                0,
                "2026-11-21 08:49:00+00:00",
            ),
        )
        # Subagent row should be filtered out
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "agy-subagent-1",
                "Subagent",
                "Internal",
                3,
                "2026-11-21 08:51:00+00:00",
                "[]",
                "",
                "agy-conv-1",
                0,
                0,
                "0001-01-01 00:00:00+00:00",
            ),
        )
        con.commit()
        con.close()

    def _create_claude_session(self) -> None:
        p = self.paths["claude_dir"] / "projects" / "-home-test-Work" / "claude-sess-1.jsonl"
        records = [
            {
                "type": "user",
                "cwd": str(self.paths["home"] / "Work"),
                "gitBranch": "main",
                "timestamp": "2026-11-21T08:30:00.000Z",
                "message": {"content": "<local-command-caveat>ignored</local-command-caveat>"},
            },
            {
                "type": "user",
                "cwd": str(self.paths["home"] / "Work"),
                "gitBranch": "main",
                "timestamp": "2026-11-21T08:31:00.000Z",
                "message": {"content": "Fix <b>onedrive</b> sync issue"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-11-21T08:32:00.000Z",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "secret thought"},
                        {"type": "text", "text": "I found the OneDrive sync bug."},
                    ]
                },
            },
            {"type": "ai-title", "aiTitle": "OneDrive Sync Fix"},
            {"type": "custom-title", "customTitle": "OneDrive Plugin Work"},
            {"type": "last-prompt", "lastPrompt": "Fix <b>onedrive</b> sync issue"},
        ]
        p.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    def test_collectors_and_metadata_roundtrip(self) -> None:
        self._create_agy_db()
        self._create_claude_session()

        agy_items = sessions.collect_agy_sessions(self.paths, {})
        self.assertEqual(len(agy_items), 1)
        self.assertEqual(agy_items[0]["id"], "agy-conv-1")
        self.assertEqual(agy_items[0]["count"], 12)

        claude_items = sessions.collect_claude_sessions(self.paths, {})
        self.assertEqual(len(claude_items), 1)
        self.assertEqual(claude_items[0]["id"], "claude-sess-1")
        self.assertEqual(claude_items[0]["title"], "OneDrive Plugin Work")
        self.assertEqual(claude_items[0]["gitBranch"], "main")
        # Ensure thinking and local-command-caveat were excluded
        texts = [m["text"] for m in claude_items[0]["recentMessages"]]
        self.assertFalse(any("secret thought" in t for t in texts))
        self.assertFalse(any("local-command-caveat" in t for t in texts))

        # Test metadata mutations via CLI helper
        args = type("Args", (), {
            "provider": "claude",
            "id": "claude-sess-1",
            "pin": "true",
            "archive": None,
            "nickname": "My Custom Name",
            "add_tag": "OneDrive",
            "remove_tag": None,
        })()
        res = sessions.cmd_set_meta(self.paths, args)
        self.assertTrue(res["ok"])
        self.assertTrue(res["meta"]["pinned"])
        self.assertEqual(res["meta"]["nickname"], "My Custom Name")
        self.assertEqual(res["meta"]["tags"], ["onedrive"])

        # Archiving clears pinned
        args2 = type("Args", (), {
            "provider": "claude",
            "id": "claude-sess-1",
            "pin": None,
            "archive": "true",
            "nickname": None,
            "add_tag": None,
            "remove_tag": "onedrive",
        })()
        res2 = sessions.cmd_set_meta(self.paths, args2)
        self.assertFalse(res2["meta"]["pinned"])
        self.assertTrue(res2["meta"]["archived"])
        self.assertEqual(res2["meta"]["tags"], [])

    def test_codex_threads_and_window(self):
        home = self.paths["codex_dir"]
        folder = home / "sessions"
        folder.mkdir(parents=True)
        sid = "00000000-0000-0000-0000-000000000001"
        log = folder / f"rollout-date-{sid}.jsonl"
        def event(kind, text):
            item = {"type": kind, "content": [{"text": text}]}
            return json.dumps({"type": "event_msg", "payload": {"type": "item_completed", "item": item}})
        log.write_text("\n".join([event("UserMessage", "question"), event("CommandExecution", "private"),
                                  event("AgentMessage", "reply"), "{broken"]))
        db = sqlite3.connect(home / "state_5.sqlite")
        db.execute("CREATE TABLE threads(id, source, archived, title, name, first_user_message, cwd, updated_at, git_branch, rollout_path)")
        for key, source, archived in [(sid, "cli", 0), ("child", "subagent", 0), ("old", "cli", 1)]:
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (key, source, archived, "title", "Renamed", "first", "/work", 1700000000, "main", str(log)))
        db.commit()
        db.close()
        proc = home / "123"
        (proc / "fd").mkdir(parents=True)
        (proc / "fd/1").symlink_to(log)
        (proc / "fd/2").symlink_to(home / "thread-writer-locks" / (sid + ".lock"))
        self.assertEqual(sessions.codex_open_ids(proc, home), {sid})
        self.assertEqual(sessions.codex_messages(folder, log, sid), [])
        live = {("codex", sid): {"windowAddress": "0x12"}, ("codex", "child"): {}}
        with mock.patch.object(sessions, "detect_live_sessions", return_value=live):
            row, = sessions.cmd_list(self.paths)["sessions"]
            self.assertEqual(row["title"], "Renamed")
            self.assertEqual(row["windowAddress"], "0x12")
            self.assertEqual(row["updatedAtMs"], 1700000000000)
            self.assertEqual([m["text"] for m in row["recentMessages"]], ["question", "reply"])
            self.assertEqual(sessions.cmd_live_count(self.paths)["codexCount"], 1)
            sessions.save_metadata(self.paths["meta_file"], {"codex:" + sid: {"archived": True}})
            self.assertEqual(sessions.cmd_live_count(self.paths)["codexCount"], 0)

    def test_folder_browser_and_launch(self):
        home = self.paths["home"]
        work = home / "Work"
        folder = work / "two words $(false)"
        folder.mkdir()
        (work / "file").touch()
        self.assertEqual(sessions.list_folders("~/Work", home)["folders"], [str(folder)])
        self.assertEqual(sessions.list_folders(str(folder), home)["parent"], str(work))
        for bad in ["relative", "~/Work/file", "~/missing", ""]:
            with self.assertRaises((ValueError, OSError)):
                sessions.list_folders(bad, home)
        terminal = home / "omarchy-launch-tui"
        terminal.write_text('#!/bin/bash\nprintf "%s\\n" "$PWD" "$@"\n')
        terminal.chmod(0o700)
        for name in ("omarchy-cmd-missing", "omarchy-notification-send"):
            (home / name).symlink_to("/usr/bin/false")
        env = {"CLAUDE_CONFIG_DIR": str(home / ".claude"), "HOME": str(home), "PATH": f"{home}:/usr/bin", "CODEX_HOME": str(home / ".codex")}
        def launch(*args):
            return subprocess.run([PLUGIN_DIR / "launch-session.sh", *args], env=env, text=True, capture_output=True)
        for provider in sessions.VALID_PROVIDERS:
            result = launch("new", provider, str(folder))
            self.assertEqual(result.stdout.splitlines(), [str(folder), "--app-id=org.omarchy.agent", provider], result.stderr)
        self.assertEqual(launch("resume", "codex", "abc", str(folder)).stdout.splitlines()[-3:], ["codex", "resume", "abc"])
        self.assertNotEqual(launch("new", "codex", str(work / "missing")).returncode, 0)
        self.assertNotEqual(launch("resume", "codex", "--bad", str(folder)).returncode, 0)

    def test_live_count_excludes_subagents_and_archived(self) -> None:
        self._create_agy_db()
        # Archive claude-sess-1 in metadata
        sessions.save_metadata(
            self.paths["meta_file"],
            {
                "claude:claude-sess-1": {
                    "pinned": False,
                    "archived": True,
                    "nickname": "",
                    "tags": [],
                }
            },
        )
        fake_live = {
            ("agy", "agy-conv-1"): {"pid": 100, "windowAddress": "0x1", "hyprWorkspace": "1"},
            ("agy", "agy-subagent-1"): {"pid": 100, "windowAddress": "0x1", "hyprWorkspace": "1"},
            ("claude", "claude-sess-1"): {"pid": 200, "windowAddress": "0x2", "hyprWorkspace": "1"},
            ("claude", "claude-sess-2"): {"pid": 201, "windowAddress": "0x3", "hyprWorkspace": "2"},
        }
        with mock.patch.object(sessions, "detect_live_sessions", return_value=fake_live):
            counts = sessions.cmd_live_count(self.paths)
        self.assertEqual(counts["agyCount"], 1)
        self.assertEqual(counts["claudeCount"], 1)
        self.assertEqual(counts["liveCount"], 2)

    def test_bulk_set_meta_archive_unarchive_and_validation(self) -> None:
        # Pre-seed metadata: one pinned with nickname, one plain
        sessions.save_metadata(
            self.paths["meta_file"],
            {
                "claude:s1": {
                    "pinned": True,
                    "archived": False,
                    "nickname": "Keep Nickname",
                    "tags": ["work"],
                },
                "agy:s2": {
                    "pinned": False,
                    "archived": False,
                    "nickname": "",
                    "tags": [],
                },
            },
        )

        # Bulk archive with valid, duplicate, and invalid keys
        args = type("Args", (), {
            "keys_json": json.dumps([
                "claude:s1",
                "agy:s2",
                "claude:s1",  # duplicate
                "badprov:s3",
                "claude:../etc/passwd",
                "no-colon",
                12345,
            ]),
            "key": ["agy:s3"],
            "archive": "true",
            "pin": None,
        })()
        res = sessions.cmd_bulk_set_meta(self.paths, args)
        self.assertTrue(res["ok"])
        self.assertEqual(res["updated"], 3)
        self.assertEqual(res["skipped"], 4)
        self.assertEqual(res["keys"], ["claude:s1", "agy:s2", "agy:s3"])

        meta = sessions.load_metadata(self.paths["meta_file"])
        self.assertTrue(meta["claude:s1"]["archived"])
        self.assertFalse(meta["claude:s1"]["pinned"])
        self.assertEqual(meta["claude:s1"]["nickname"], "Keep Nickname")
        self.assertEqual(meta["claude:s1"]["tags"], ["work"])
        self.assertTrue(meta["agy:s2"]["archived"])
        self.assertTrue(meta["agy:s3"]["archived"])

        # Bulk unarchive: agy:s2 and agy:s3 become all-default and are pruned; claude:s1 stays (has nickname/tags)
        args_unarch = type("Args", (), {
            "keys_json": json.dumps(["claude:s1", "agy:s2", "agy:s3"]),
            "key": None,
            "archive": "false",
            "pin": None,
        })()
        res2 = sessions.cmd_bulk_set_meta(self.paths, args_unarch)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["updated"], 3)
        meta2 = sessions.load_metadata(self.paths["meta_file"])
        self.assertIn("claude:s1", meta2)
        self.assertFalse(meta2["claude:s1"]["archived"])
        self.assertNotIn("agy:s2", meta2)
        self.assertNotIn("agy:s3", meta2)

        # Error handling: invalid JSON, non-array JSON, missing action flags
        with self.assertRaises(ValueError):
            sessions.cmd_bulk_set_meta(
                self.paths,
                type("Args", (), {"keys_json": "{bad", "key": None, "archive": "true", "pin": None})(),
            )
        with self.assertRaises(ValueError):
            sessions.cmd_bulk_set_meta(
                self.paths,
                type("Args", (), {"keys_json": '{"a":1}', "key": None, "archive": "true", "pin": None})(),
            )
        with self.assertRaises(ValueError):
            sessions.cmd_bulk_set_meta(
                self.paths,
                type("Args", (), {"keys_json": '["claude:s1"]', "key": None, "archive": None, "pin": None})(),
            )


class TestFocusWindow(unittest.TestCase):
    def _monitors(self, active_ws: int = 1, special_name: str = "") -> list[dict]:
        return [
            {
                "id": 0,
                "name": "HDMI-A-1",
                "focused": True,
                "activeWorkspace": {"id": active_ws, "name": str(active_ws), "type": "normal"},
                "specialWorkspace": {"name": special_name},
            },
            {
                "id": 1,
                "name": "DP-1",
                "focused": False,
                "activeWorkspace": {"id": 4, "name": "4", "type": "normal"},
                "specialWorkspace": {"name": ""},
            },
        ]

    def test_focus_minimized_restores_to_active_workspace(self) -> None:
        clients = [
            {
                "address": "0x561fe5551740",
                "pid": 31882,
                "monitor": 0,
                "workspace": {"name": "special:minimized", "type": "special"},
            }
        ]
        dispatched: list[tuple[str, list[str]]] = []

        def fake_query(args: list[str], timeout: float = 1.5):
            if args == ["clients"]:
                return clients
            if args == ["monitors"]:
                return self._monitors(active_ws=3)
            return None

        def fake_dispatch(lua_expr: str, legacy_args: list[str], timeout: float = 2.0) -> bool:
            dispatched.append((lua_expr, legacy_args))
            return True

        with mock.patch.object(sessions, "hypr_query_json", side_effect=fake_query), \
             mock.patch.object(sessions, "hypr_dispatch", side_effect=fake_dispatch):
            res = sessions.focus_window("0x561fe5551740")

        self.assertTrue(res["ok"])
        self.assertEqual(res["actions"], ["restore_minimized:3", "focus", "raise"])
        self.assertEqual(
            dispatched[0][0],
            'hl.dsp.window.move({ workspace = "3", window = "address:0x561fe5551740" })',
        )
        self.assertEqual(
            dispatched[1][0],
            'hl.dsp.focus({ window = "address:0x561fe5551740" })',
        )
        self.assertEqual(
            dispatched[2][0],
            'hl.dsp.window.alter_zorder({ mode = "top", window = "address:0x561fe5551740" })',
        )

    def test_focus_cross_workspace_and_multimonitor(self) -> None:
        clients = [
            {
                "address": "0xabc123",
                "pid": 42,
                "monitor": 1,
                "workspace": {"id": 5, "name": "5", "type": "normal"},
            }
        ]
        dispatched: list[tuple[str, list[str]]] = []

        def fake_query(args: list[str], timeout: float = 1.5):
            if args == ["clients"]:
                return clients
            if args == ["monitors"]:
                return self._monitors(active_ws=1)
            return None

        def fake_dispatch(lua_expr: str, legacy_args: list[str], timeout: float = 2.0) -> bool:
            dispatched.append((lua_expr, legacy_args))
            return True

        with mock.patch.object(sessions, "hypr_query_json", side_effect=fake_query), \
             mock.patch.object(sessions, "hypr_dispatch", side_effect=fake_dispatch):
            res = sessions.focus_window("0xabc123")

        self.assertTrue(res["ok"])
        self.assertEqual(res["actions"], ["switch_workspace:5", "focus", "raise"])
        self.assertEqual(dispatched[0][0], 'hl.dsp.focus({ workspace = "5" })')

    def test_focus_regular_closes_obscuring_special_workspace(self) -> None:
        clients = [
            {
                "address": "0xabc123",
                "pid": 42,
                "monitor": 0,
                "workspace": {"id": 1, "name": "1", "type": "normal"},
            }
        ]
        dispatched: list[tuple[str, list[str]]] = []

        def fake_query(args: list[str], timeout: float = 1.5):
            if args == ["clients"]:
                return clients
            if args == ["monitors"]:
                return self._monitors(active_ws=1, special_name="special:scratchpad")
            return None

        def fake_dispatch(lua_expr: str, legacy_args: list[str], timeout: float = 2.0) -> bool:
            dispatched.append((lua_expr, legacy_args))
            return True

        with mock.patch.object(sessions, "hypr_query_json", side_effect=fake_query), \
             mock.patch.object(sessions, "hypr_dispatch", side_effect=fake_dispatch):
            res = sessions.focus_window("0xabc123")

        self.assertEqual(res["actions"], ["close_special:scratchpad", "focus", "raise"])
        self.assertEqual(dispatched[0][0], 'hl.dsp.workspace.toggle_special("scratchpad")')

    def test_focus_other_monitor_switches_before_closing_special(self) -> None:
        clients = [
            {
                "address": "0xabc999",
                "pid": 42,
                "monitor": 1,
                "workspace": {"id": 4, "name": "4", "type": "normal"},
            }
        ]
        monitors = self._monitors(active_ws=1, special_name="")
        monitors[1]["specialWorkspace"] = {"name": "special:scratchpad"}
        dispatched: list[tuple[str, list[str]]] = []

        def fake_query(args: list[str], timeout: float = 1.5):
            if args == ["clients"]:
                return clients
            if args == ["monitors"]:
                return monitors
            return None

        def fake_dispatch(lua_expr: str, legacy_args: list[str], timeout: float = 2.0) -> bool:
            dispatched.append((lua_expr, legacy_args))
            return True

        with mock.patch.object(sessions, "hypr_query_json", side_effect=fake_query), \
             mock.patch.object(sessions, "hypr_dispatch", side_effect=fake_dispatch):
            res = sessions.focus_window("0xabc999")

        self.assertEqual(
            res["actions"],
            ["switch_workspace:4", "close_special:scratchpad", "focus", "raise"],
        )
        self.assertEqual(dispatched[0][0], 'hl.dsp.focus({ workspace = "4" })')
        self.assertEqual(dispatched[1][0], 'hl.dsp.workspace.toggle_special("scratchpad")')

    def test_focus_other_special_workspace_hidden_vs_open(self) -> None:
        clients = [
            {
                "address": "0xdef456",
                "pid": 99,
                "monitor": 0,
                "workspace": {"name": "special:scratchpad", "type": "special"},
            }
        ]
        # Case 1: hidden -> opens special workspace
        dispatched: list[tuple[str, list[str]]] = []
        with mock.patch.object(
            sessions,
            "hypr_query_json",
            side_effect=lambda args, timeout=1.5: clients if args == ["clients"] else self._monitors(1, ""),
        ), mock.patch.object(
            sessions,
            "hypr_dispatch",
            side_effect=lambda lua, leg, timeout=2.0: (dispatched.append((lua, leg)) or True),
        ):
            res = sessions.focus_window("0xdef456")
        self.assertEqual(res["actions"], ["open_special:scratchpad", "focus", "raise"])
        self.assertEqual(dispatched[0][0], 'hl.dsp.workspace.toggle_special("scratchpad")')

        # Case 2: already open -> does NOT toggle it closed
        dispatched.clear()
        with mock.patch.object(
            sessions,
            "hypr_query_json",
            side_effect=lambda args, timeout=1.5: clients if args == ["clients"] else self._monitors(1, "special:scratchpad"),
        ), mock.patch.object(
            sessions,
            "hypr_dispatch",
            side_effect=lambda lua, leg, timeout=2.0: (dispatched.append((lua, leg)) or True),
        ):
            res = sessions.focus_window("0xdef456")
        self.assertEqual(res["actions"], ["focus", "raise"])

    def test_focus_rejects_invalid_and_missing_window(self) -> None:
        with self.assertRaises(ValueError):
            sessions.focus_window('0x1"}); os.execute("id")')

        with mock.patch.object(sessions, "hypr_query_json", return_value=[]):
            with self.assertRaises(RuntimeError):
                sessions.focus_window("0xdeadbeef")

    def test_hypr_dispatch_falls_back_to_legacy(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if len(calls) == 1:
                return subprocess.CompletedProcess(cmd, 7, stdout="error: syntax", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with mock.patch.object(sessions.subprocess, "run", side_effect=fake_run):
            ok = sessions.hypr_dispatch(
                'hl.dsp.focus({ window = "address:0x1" })',
                ["focuswindow", "address:0x1"],
            )
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], ["hyprctl", "dispatch", "focuswindow", "address:0x1"])


class TestUiSafetyAndStaticChecks(unittest.TestCase):
    def test_qml_plain_text_and_style_duration_rules(self) -> None:
        qml_files = list(PLUGIN_DIR.glob("*.qml"))
        self.assertGreaterEqual(len(qml_files), 3)
        for qml in qml_files:
            content = qml.read_text(encoding="utf-8")
            # Every bare Text { block must set textFormat: Text.PlainText
            for m in re.finditer(r"(?<![A-Za-z0-9_])Text\s*\{", content):
                window = content[m.start() : m.start() + 260]
                self.assertIn(
                    "textFormat: Text.PlainText",
                    window,
                    f"Bare Text without Text.PlainText in {qml.name}",
                )
            # Every duration: in QML animations must use Style.duration(...)
            for m in re.finditer(r"\bduration\s*:\s*([^\n]+)", content):
                rhs = m.group(1).strip()
                self.assertTrue(
                    rhs.startswith("Style.duration("),
                    f"Hardcoded animation duration '{rhs}' in {qml.name}",
                )

    def test_js_markup_neutralization(self) -> None:
        js_path = PLUGIN_DIR / "SessionsLogic.js"
        js_src = js_path.read_text(encoding="utf-8")
        # Strip QML-only `.pragma library` directive and verify with node if available
        cleaned = re.sub(r"^\.pragma\s+library\s*", "", js_src, count=1)
        node = subprocess.run(["which", "node"], capture_output=True, text=True)
        if node.returncode != 0:
            self.assertIn("replace(/</g, \"&lt;\")", js_src)
            return
        script = cleaned + """
const assert = require('assert');
const evil = '<img src="https://example.invalid/tracker"> & <b>bold</b>';
const safe = neutralizeMarkup(evil, 200);
assert(!safe.includes('<'), 'must escape <');
assert(!safe.includes('>'), 'must escape >');
assert(safe.includes('&lt;img'), 'must escape tag');
const trunc = neutralizeMarkup('a & b < c', 5);
assert(!trunc.includes('&a…') && !trunc.includes('&am…'), 'must not split HTML entities on truncation');
assert(trunc.includes('&amp;'), 'must keep intact escaped entity');
assert.strictEqual(isValidSessionId('ca77f08b-d76a-4481-971e-59638e2f257e'), true);
assert.strictEqual(isValidSessionId('../bad'), false);
assert.strictEqual(isValidWindowAddress('0x55f34b7a8ef0'), true);
assert.strictEqual(isValidWindowAddress('0x1;id'), false);
const codex = { id: 'c1', provider: 'codex', recentMessages: [{text: 'needle'}] };
assert.deepStrictEqual(filterSessions([codex], 'codex', '', 'needle'), [codex]);
assert.deepStrictEqual(filterSessions([codex], 'agy', '', ''), []);
const filtered = filterSessions([
  { id: 'a1', provider: 'claude', title: 'OneDrive work', hyprWorkspace: 'special:minimized', updatedAtMs: 100, pinned: false, running: false, archived: false, tags: ['onedrive'] },
  { id: 'a2', provider: 'agy', title: 'Plugin', hyprWorkspace: '1', updatedAtMs: 50, pinned: true, running: false, archived: false, tags: [] },
  { id: 'a3', provider: 'agy', title: 'Old', updatedAtMs: 200, pinned: false, running: false, archived: true, tags: [] },
], 'all', '', '');
assert.deepStrictEqual(filtered.map(s => s.id), ['a2', 'a1']);
const byWs = filterSessions([
  { id: 'a1', provider: 'claude', title: 'OneDrive work', hyprWorkspace: 'special:minimized', updatedAtMs: 100, pinned: false, running: true, archived: false, tags: [] },
  { id: 'a2', provider: 'agy', title: 'Plugin', hyprWorkspace: '1', updatedAtMs: 50, pinned: false, running: true, archived: false, tags: [] },
], 'all', '', 'minimized');
assert.deepStrictEqual(byWs.map(s => s.id), ['a1']);

// Age filtering (0, 7, 14, 30 days) and bulk select eligibility
const DAY = 86400000;
const NOW = 1790000000000;
const ageItems = [
  { id: 'fresh', provider: 'claude', title: 'Fresh', updatedAtMs: NOW - 2 * DAY, pinned: false, running: false, archived: false, tags: [] },
  { id: 'd10', provider: 'claude', title: 'Ten days', updatedAtMs: NOW - 10 * DAY, pinned: false, running: false, archived: false, tags: [] },
  { id: 'd20', provider: 'agy', title: 'Twenty days', updatedAtMs: NOW - 20 * DAY, pinned: true, running: false, archived: false, tags: [] },
  { id: 'd45', provider: 'agy', title: 'Forty-five days', updatedAtMs: NOW - 45 * DAY, pinned: false, running: true, archived: false, tags: [] },
  { id: 'd40', provider: 'claude', title: 'Forty days', updatedAtMs: NOW - 40 * DAY, pinned: false, running: false, archived: false, tags: [] },
  { id: 'nodate', provider: 'claude', title: 'No date', updatedAtMs: 0, pinned: false, running: false, archived: false, tags: [] },
];
assert.strictEqual(filterSessions(ageItems, 'all', '', '', 0, NOW).length, 6);
assert.deepStrictEqual(
  filterSessions(ageItems, 'all', '', '', 7, NOW).map(s => s.id).sort(),
  ['d10', 'd20', 'd40', 'd45']
);
assert.deepStrictEqual(
  filterSessions(ageItems, 'all', '', '', 14, NOW).map(s => s.id).sort(),
  ['d20', 'd40', 'd45']
);
assert.deepStrictEqual(
  filterSessions(ageItems, 'all', '', '', 30, NOW).map(s => s.id).sort(),
  ['d40', 'd45']
);
assert.deepStrictEqual(
  collectBulkSelectableKeys(filterSessions(ageItems, 'all', '', '', 14, NOW)),
  ['claude:d40']
);
assert.strictEqual(isBulkSelectable(ageItems[2]), false); // pinned
assert.strictEqual(isBulkSelectable(ageItems[3]), false); // running
assert.strictEqual(isBulkSelectable(ageItems[4]), true);  // normal
console.log('JS_OK');
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        self.assertIn("JS_OK", res.stdout)


class TestLaunchSettings(unittest.TestCase):
    def test_defaults_when_missing_or_unconfigured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "shell.json"
            self.assertEqual(
                sessions.load_launch_settings(missing),
                {"claudePermissionMode": "default", "agySkipPermissions": False},
            )

            missing.write_text('{"bar": {"widgets": {"right": [{"id": "gittyio.sessions"}]}}}', encoding="utf-8")
            self.assertEqual(
                sessions.load_launch_settings(missing),
                {"claudePermissionMode": "default", "agySkipPermissions": False},
            )

    def test_opt_in_and_rejects_untrusted_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "shell.json"
            cfg.write_text(
                json.dumps(
                    {
                        "bar": {
                            "widgets": {
                                "right": [
                                    {
                                        "id": "gittyio.sessions",
                                        "claudePermissionMode": "auto",
                                        "agySkipPermissions": True,
                                    }
                                ]
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                sessions.load_launch_settings(cfg),
                {"claudePermissionMode": "auto", "agySkipPermissions": True},
            )

            # Untrusted / injected values fall back to safe defaults
            cfg.write_text(
                json.dumps(
                    {
                        "bar": {
                            "widgets": {
                                "right": [
                                    {
                                        "id": "gittyio.sessions",
                                        "claudePermissionMode": "auto; rm -rf /",
                                        "agySkipPermissions": "true",
                                    }
                                ]
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                sessions.load_launch_settings(cfg),
                {"claudePermissionMode": "default", "agySkipPermissions": False},
            )


if __name__ == "__main__":
    unittest.main()
