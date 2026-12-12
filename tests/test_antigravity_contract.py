import asyncio
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from backend import (
    agent_activity,
    agent_sessions as sessions,
    agent_updates,
    antigravity_sessions,
    completion_notifications,
    config,
    main,
    store,
    terminal_launch,
    terminal_lookup,
    terminal_permissions as permissions,
    terminal_restart as restart,
    tmux_mgr,
    workspaces,
)


def _init_summary_db(db_path: Path, rows: list[tuple]):
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY,
                title TEXT,
                summary_pb BLOB,
                workspace_uris TEXT,
                parent_conversation_id TEXT,
                status TEXT,
                created_time TEXT,
                last_modified_time TEXT,
                last_user_View_time TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE conversation_parents (
                child_conversation_id TEXT PRIMARY KEY,
                parent_conversation_id TEXT NOT NULL
            )
            """
        )
        for cid, title, uris, parent, mtime in rows:
            conn.execute(
                """
                INSERT INTO conversation_summaries (
                    conversation_id, title, workspace_uris, parent_conversation_id, last_modified_time
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (cid, title, json.dumps(uris), parent, mtime),
            )
            if parent:
                conn.execute(
                    "INSERT INTO conversation_parents (child_conversation_id, parent_conversation_id) VALUES (?, ?)",
                    (cid, parent),
                )
        conn.commit()
    finally:
        conn.close()


class AntigravityContractTests(unittest.TestCase):
    def setUp(self):
        self.prev_umask = os.umask(0o022)
        self.addCleanup(os.umask, self.prev_umask)
        self.temp = tempfile.TemporaryDirectory(prefix="webcc-agy-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.ws_dir = self.root / "ws-state"
        self.ws_dir.mkdir(mode=0o700)
        self.agy_home = self.root / "agy-home"
        self.agy_home.mkdir()
        self.workspace = self.root / "workspace" / "my project"
        self.workspace.mkdir(parents=True)

        p_runtime = patch.object(config, "AGENT_RUNTIME_DIR", self.runtime)
        p_runtime.start()
        self.addCleanup(p_runtime.stop)
        p_ws = patch.object(workspaces, "DB", self.ws_dir / "state.sqlite3")
        p_ws.start()
        self.addCleanup(p_ws.stop)

    def test_antigravity_launch_and_shell_wrapper_contract(self):
        launch_new = main._launch_cmd("antigravity", "new")
        launch_cont = main._launch_cmd("antigravity", "continue")
        self.assertTrue(launch_new.endswith("; _cc_web_antigravity"))
        self.assertTrue(launch_cont.endswith("; _cc_web_antigravity --continue"))
        for flag in ("--dangerously-skip-permissions", "--sandbox", "--mode"):
            self.assertNotIn(flag, launch_new)

        home = self.root / "shell-home"
        home.mkdir()
        (home / ".hushlogin").touch()
        releases_dir = self.root / "releases" / "agy-1.5.10"
        releases_dir.mkdir(parents=True)
        binary = releases_dir / "antigravity"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "print(json.dumps({'argv': sys.argv[1:], 'no_update': os.environ.get('AGY_CLI_DISABLE_AUTO_UPDATE', '')}))\n"
        )
        binary.chmod(0o700)

        with patch.object(config, "ANTIGRAVITY_BIN", str(binary)), patch.object(
            config, "TERMINAL_LAUNCHER_DIR", self.root / "launchers"
        ), patch.dict(os.environ, {"HOME": str(home), "BASH_ENV": "", "ENV": ""}):
            cmd = main._launch_cmd("antigravity", "new")
            env = {**os.environ, **terminal_launch.session_environment()}
            self.assertTrue((self.root / "launchers" / "antigravity").is_file())
            self.assertTrue((self.root / "launchers" / "agy").is_file())

            conv_id = str(uuid.uuid4())
            script = (
                f"{cmd}\n"
                f"agy --conversation {shlex.quote(conv_id)} --mode plan\n"
                "agy --remote-control || echo RC_BLOCKED=$?\n"
            )
            for shell in ("bash", "sh"):
                with self.subTest(shell=shell):
                    res = subprocess.run(
                        [shell, "-ic", script],
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=8,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
                    self.assertEqual(json.loads(lines[0]), {"argv": [], "no_update": "1"})
                    self.assertEqual(
                        json.loads(lines[1]),
                        {"argv": ["--conversation", conv_id, "--mode", "plan"], "no_update": "1"},
                    )
                    self.assertIn("RC_BLOCKED=64", lines[2])

    def test_antigravity_interactive_filter_skips_one_shot_and_subcommands(self):
        self.assertEqual(sessions.native_agent({"comm": "agy"}), "antigravity")
        self.assertEqual(sessions.native_agent({"comm": "antigravity"}), "antigravity")
        self.assertTrue(sessions.interactive("antigravity", []))
        self.assertTrue(sessions.interactive("antigravity", ["--continue"]))
        self.assertTrue(sessions.interactive("antigravity", ["--conversation", str(uuid.uuid4()), "--mode", "plan"]))
        for non_interactive in (
            ["-p", "hello"],
            ["--print", "hello"],
            ["--help"],
            ["--version"],
            ["update"],
            ["mcp", "list"],
            ["auth", "status"],
        ):
            with self.subTest(args=non_interactive):
                self.assertFalse(sessions.interactive("antigravity", non_interactive))

    def test_antigravity_process_bound_discovery_and_subagent_filtering(self):
        root_id = str(uuid.uuid4())
        sub_id = str(uuid.uuid4())
        decoy_id = str(uuid.uuid4())
        missing_id = str(uuid.uuid4())
        uri = self.workspace.resolve().as_uri()

        _init_summary_db(
            self.agy_home / "conversation_summaries.db",
            [
                (root_id, "Root session", [uri], "", "2026-11-18T00:10:00Z"),
                (sub_id, "Subagent task", [uri], root_id, "2026-11-18T00:11:00Z"),
                (decoy_id, "Unrelated newer session", [uri], "", "2026-11-18T00:59:00Z"),
            ],
        )
        for cid in (root_id, sub_id, decoy_id):
            tpath = self.agy_home / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True)
            tpath.write_text(json.dumps({"type": "USER_INPUT", "status": "DONE"}) + "\n", encoding="utf-8")

        log_dir = self.agy_home / "log"
        log_dir.mkdir()
        cli_log = log_dir / "cli-20261118_001000.log"
        cli_log.write_text(
            f"2026/11/18 00:10:01 [PolicyGuardian] Created new Guardian for conversation {root_id}\n"
            f"2026/11/18 00:10:05 [PolicyGuardian] Created new Guardian for conversation {sub_id}\n",
            encoding="utf-8",
        )

        pid = os.getpid()
        proc = sessions.process(pid)
        record = {
            "agent": "antigravity",
            "pid": pid,
            "start": proc["start"],
            "boot": sessions.boot_id(),
            "cwd": str(self.workspace),
            "home": str(self.agy_home),
            "args": [],
        }
        with cli_log.open("r", encoding="utf-8"), patch.object(
            sessions, "descendants", return_value=[pid]
        ), patch.object(sessions, "process", return_value={**proc, "comm": "agy"}):
            discovered = antigravity_sessions.discover(record)
            self.assertIsNotNone(discovered)
            self.assertEqual(discovered["session_id"], root_id)

        # Missing --conversation flag logged by CLI must be rejected rather than trusted
        missing_log = log_dir / "cli-20261118_001200.log"
        missing_log.write_text(
            f"2026/11/18 00:12:00 Conversation {missing_id} not found, ignoring --conversation flag\n",
            encoding="utf-8",
        )
        bad_record = {**record, "args": ["--conversation", missing_id]}
        with missing_log.open("r", encoding="utf-8"), patch.object(
            sessions, "descendants", return_value=[pid]
        ), patch.object(sessions, "process", return_value={**proc, "comm": "agy"}):
            self.assertIsNone(antigravity_sessions.discover(bad_record))

        # Without process open fds or explicit --conversation, never guess decoy_id on disk
        with patch.object(sessions, "descendants", return_value=[pid]), patch.object(
            sessions, "process", return_value={**proc, "comm": "agy"}
        ):
            self.assertIsNone(antigravity_sessions.discover(record))

    def _presence_fixture(self):
        ids = [str(uuid.uuid4()) for _ in range(4)]
        root_id, other_id, sub_id, outside_id = ids
        uri = self.workspace.resolve().as_uri()
        _init_summary_db(self.agy_home / "conversation_summaries.db", [
            (root_id, "Root", [uri], "", "2026-12-11T00:00:00Z"),
            (other_id, "Other root", [uri], "", "2026-12-11T00:01:00Z"),
            (sub_id, "Child", [uri], root_id, "2026-12-11T00:02:00Z"),
            (outside_id, "Other workspace", [self.root.as_uri()], "", "2026-12-11T00:03:00Z"),
        ])
        (self.agy_home / "presence").mkdir()
        (self.agy_home / "conversations").mkdir()
        for cid in ids:
            antigravity_sessions.state_path(self.agy_home, cid).write_bytes(b"session")
        pid = os.getpid()
        proc = sessions.process(pid)
        record = {"agent": "antigravity", "pid": pid, "start": proc["start"],
                  "boot": sessions.boot_id(), "home": str(self.agy_home),
                  "cwd": str(self.workspace), "args": [], "run": "presence-run"}
        for mock in (patch.object(sessions, "descendants", return_value=[pid]),
                     patch.object(sessions, "process", return_value={**proc, "comm": "agy"})):
            mock.start()
            self.addCleanup(mock.stop)
        return record, ids

    @contextmanager
    def _presence_lock(self, cid, lock=True):
        path = self.agy_home / "presence" / (cid + ".lock")
        with path.open("w+") as stream:
            if lock:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield path, stream

    def test_presence_auto_binds_and_restart_preview_is_ready(self):
        record, (cid, _, _, _) = self._presence_fixture()
        sessions.save("presence01", record)
        pane = {"id": "%1", "pid": record["pid"], "cwd": str(self.workspace)}
        with self._presence_lock(cid), patch.object(restart, "_existing_pane", return_value=pane), patch.object(
            restart, "_foreground", return_value={"pid": record["pid"], "start": record["start"], "comm": "antigravity"}
        ), patch.object(restart, "_send") as send:
            preview = restart.inspect("presence01", {"type": "antigravity"})
            self.assertTrue(preview["ready"])
            self.assertEqual(preview["sessionId"], cid)
            self.assertNotIn("canBind", preview)
            saved = sessions.load("presence01")
            self.assertTrue(saved["identity_seen"])
            self.assertEqual(saved["session_id"], cid)
            self.assertEqual(sessions.load("presence01", suffix=".saved.json")["session_id"], cid)
            self.assertEqual(restart.resume_arguments(saved)[-2:], ["--conversation", cid])
            send.assert_not_called()

    def test_presence_overrides_stale_logs_and_launch_arguments(self):
        record, (cid, old, _, _) = self._presence_fixture()
        log = self.agy_home / "log" / "cli.log"
        log.parent.mkdir()
        log.write_text(f"[PolicyGuardian] Created new Guardian for conversation {old}\n")
        with self._presence_lock(cid), log.open():
            found = antigravity_sessions.discover({**record, "args": ["--conversation", old]})
            self.assertEqual(found["session_id"], cid)

    def test_presence_multiple_roots_fail_closed(self):
        record, (cid, other, _, _) = self._presence_fixture()
        with self._presence_lock(cid), self._presence_lock(other):
            found = antigravity_sessions.discover(record)
            self.assertTrue(found["ambiguous"])
            self.assertIsNone(found["session_id"])

    def test_presence_excludes_children_in_separate_parent_table(self):
        record, (cid, _, child, _) = self._presence_fixture()
        with sqlite3.connect(self.agy_home / "conversation_summaries.db") as db:
            db.execute("UPDATE conversation_summaries SET parent_conversation_id = ''")
        with self._presence_lock(cid), self._presence_lock(child):
            self.assertEqual(antigravity_sessions.discover(record)["session_id"], cid)

    def test_presence_unlocked_or_unopened_files_are_not_identity(self):
        record, (cid, _, _, _) = self._presence_fixture()
        with self._presence_lock(cid, lock=False):
            self.assertIsNone(antigravity_sessions.discover(record))
        self.assertIsNone(antigravity_sessions.discover(record))

    def test_presence_invalid_current_session_does_not_resume_old_argument(self):
        record, (cid, old, _, outside) = self._presence_fixture()
        for invalid in (outside, cid, str(uuid.uuid4())):
            with self.subTest(invalid=invalid):
                if invalid == cid:
                    antigravity_sessions.state_path(self.agy_home, cid).unlink()
                with self._presence_lock(invalid):
                    found = antigravity_sessions.discover({**record, "args": ["--conversation", old]})
                    self.assertIsNone(found["session_id"])

    def test_presence_deleted_or_replaced_lock_is_rejected(self):
        record, (cid, _, _, _) = self._presence_fixture()
        with self._presence_lock(cid) as (path, _):
            path.unlink()
            self.assertIsNone(antigravity_sessions.discover(record))
            path.touch()
            self.assertIsNone(antigravity_sessions.discover(record))

    def test_presence_wrong_lock_owner_shared_lock_and_symlink_rejected(self):
        record, (cid, _, _, _) = self._presence_fixture()
        with self._presence_lock(cid) as (path, stream):
            descriptor = Path(f"/proc/{os.getpid()}/fd/{stream.fileno()}")
            self.assertIsNone(antigravity_sessions._presence_id(descriptor, path, self.agy_home, os.getpid() + 1))
            fcntl.flock(stream, fcntl.LOCK_SH)
            self.assertIsNone(antigravity_sessions.discover(record))
        path.unlink()
        target = self.root / "outside.lock"
        target.touch()
        path.symlink_to(target)
        with self._presence_lock(cid):
            self.assertIsNone(antigravity_sessions.discover(record))

    def test_presence_changed_process_is_rejected(self):
        record, (cid, _, _, _) = self._presence_fixture()
        with self._presence_lock(cid), patch.object(sessions, "same_process", side_effect=[True, False]):
            self.assertIsNone(antigravity_sessions.discover(record)["session_id"])

    def test_presence_switch_updates_saved_identity(self):
        record, (cid, other, _, _) = self._presence_fixture()
        sessions.save("presence01", record)
        with self._presence_lock(cid):
            first = antigravity_sessions.refresh("presence01", record)
        with self._presence_lock(other):
            second = antigravity_sessions.refresh("presence01", first)
        self.assertEqual(second["session_id"], other)
        self.assertEqual(sessions.load("presence01", suffix=".saved.json")["session_id"], other)

    def test_antigravity_workspace_uris_and_readonly_sqlite_verification(self):
        conv_id = str(uuid.uuid4())
        sub_id = str(uuid.uuid4())
        uri = self.workspace.resolve().as_uri()  # includes %20 encoding
        self.assertIn("%20", uri)

        _init_summary_db(
            self.agy_home / "conversation_summaries.db",
            [
                (conv_id, "Encoded workspace", [uri], "", "2026-11-18T00:20:00Z"),
                (sub_id, "Child agent", [uri], conv_id, "2026-11-18T00:21:00Z"),
            ],
        )
        for cid in (conv_id, sub_id):
            pb = self.agy_home / "conversations" / f"{cid}.pb"
            pb.parent.mkdir(parents=True, exist_ok=True)
            pb.write_bytes(b"\x0a\x04demo")

        sub_dir = self.workspace / "subdir"
        sub_dir.mkdir()
        outside = self.root / "other"
        outside.mkdir()

        self.assertTrue(
            antigravity_sessions.exists(
                {"session_id": conv_id, "home": str(self.agy_home), "cwd": str(self.workspace)},
                check_cwd=True,
            )
        )
        # Fail-closed exact workspace match: subdirectories and sibling directories do not match
        self.assertFalse(
            antigravity_sessions.exists(
                {"session_id": conv_id, "home": str(self.agy_home), "cwd": str(sub_dir)},
                check_cwd=True,
            )
        )
        self.assertFalse(
            antigravity_sessions.exists(
                {"session_id": conv_id, "home": str(self.agy_home), "cwd": str(outside)},
                check_cwd=True,
            )
        )
        # Subagent conversation is never directly bindable as a root terminal window
        self.assertFalse(
            antigravity_sessions.exists(
                {"session_id": sub_id, "home": str(self.agy_home), "cwd": str(self.workspace)},
                check_cwd=True,
            )
        )

        # Read-only directory fallback (?mode=ro&immutable=1)
        self.agy_home.chmod(0o555)
        try:
            items, truncated = antigravity_sessions.scan_history(str(self.agy_home), identifier=conv_id)
            self.assertFalse(truncated)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["sessionId"], conv_id)
            self.assertEqual(items[0]["workspaces"], [str(self.workspace.resolve())])
        finally:
            self.agy_home.chmod(0o755)

    def test_antigravity_transcript_activity_and_durable_completions(self):
        conv_id = str(uuid.uuid4())
        tpath = self.agy_home / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        tpath.parent.mkdir(parents=True)
        pid = os.getpid()
        proc = sessions.process(pid)
        base_ts = time.time() + 10.0
        record = {
            "agent": "antigravity",
            "run": "run-agy-1",
            "pid": pid,
            "start": proc["start"],
            "boot": sessions.boot_id(),
            "launched_at": base_ts - 5.0,
            "session_id": conv_id,
            "home": str(self.agy_home),
            "cwd": str(self.workspace),
            "transcript": str(tpath),
        }
        sessions.save("agy01", record)
        tabs = [{"id": "agy01", "name": "Antigravity", "type": "antigravity", "cwd": str(self.workspace)}]

        def write_step(step: dict):
            with tpath.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(step) + "\n")

        with patch.object(store, "list_tabs", return_value=tabs):
            # Register completion reader baseline before steps arrive
            self.assertEqual(completion_notifications.unread("test-token")["unread"], [])

            write_step({"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": base_ts + 1.0})
            snap = agent_activity.status("agy01", True, record=record)
            self.assertEqual(snap["phase"], "working")

            write_step({
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": base_ts + 2.0,
                "tool_calls": [{"name": "ask_question"}],
            })
            snap = agent_activity.status("agy01", True, record=record)
            self.assertEqual(snap["phase"], "needs_attention")

            # Also verify Go nanosecond RFC3339 timestamp parsing
            ns_stamp = antigravity_sessions.parse_timestamp("2026-11-18T00:30:05.555555555+08:00")
            self.assertIsInstance(ns_stamp, float)

            write_step({
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": base_ts + 5.0,
                "content": "All done.",
                "tool_calls": [],
            })
            snap = agent_activity.status("agy01", True, record=record)
            self.assertEqual(snap["phase"], "complete")
            self.assertEqual(snap["source"], "antigravity-transcript")

            completion_notifications.collect()
            receipts = completion_notifications.unread("test-token")["unread"]
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0]["sid"], "agy01")

            # Acknowledging and re-collecting without a new step does not duplicate completion receipts
            completion_notifications.acknowledge("test-token", [receipts[0]["id"]])
            completion_notifications.collect()
            self.assertEqual(completion_notifications.unread("test-token")["unread"], [])

            write_step({
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "status": "ERROR",
                "created_at": base_ts + 9.0,
            })
            snap = agent_activity.status("agy01", True, record=record)
            self.assertEqual(snap["phase"], "error")

    def test_antigravity_permissions_restart_and_manual_bind(self):
        conv_id = str(uuid.uuid4())
        uri = self.workspace.resolve().as_uri()
        _init_summary_db(
            self.agy_home / "conversation_summaries.db",
            [(conv_id, "Permission test", [uri], "", "2026-11-18T00:40:00Z")],
        )
        tpath = self.agy_home / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        tpath.parent.mkdir(parents=True)
        tpath.write_text('{"type":"USER_INPUT","status":"DONE"}\n', encoding="utf-8")

        validated = permissions.validate("antigravity", {"mode": "plan", "sandbox": "sandbox"})
        self.assertEqual(validated, {"mode": "plan", "sandbox": "sandbox"})
        self.assertFalse(permissions.dangerous("antigravity", validated))
        self.assertTrue(permissions.dangerous("antigravity", {"mode": "bypassPermissions", "sandbox": "default"}))

        rec = {
            "agent": "antigravity",
            "session_id": conv_id,
            "cwd": str(self.workspace),
            "home": str(self.agy_home),
            "args": ["--dangerously-skip-permissions", "--mode=auto", "--sandbox", "--model", "gemini-2.5-pro"],
        }
        rewritten = permissions.rewrite(rec, {"mode": "accept-edits", "sandbox": "default"})
        self.assertEqual(permissions.current(rewritten)["values"], {"mode": "accept-edits", "sandbox": "default"})
        resumed_args = restart.resume_arguments(rewritten)
        self.assertNotIn("--dangerously-skip-permissions", resumed_args)
        self.assertNotIn("--sandbox", resumed_args)
        self.assertIn("gemini-2.5-pro", resumed_args)
        self.assertEqual(resumed_args[-2:], ["--conversation", conv_id])

        help_text = (
            "  --mode string   Permission mode: default, accept-edits, plan, auto\n"
            "  --sandbox       Run commands inside sandbox\n"
            "  --dangerously-skip-permissions  Bypass permission checks\n"
        )
        permissions.check_values("antigravity", {"mode": "accept-edits", "sandbox": "sandbox"}, help_text)
        with self.assertRaises(permissions.PermissionError):
            permissions.check_values("antigravity", {"mode": "auto", "sandbox": "default"}, "  --mode string  choices: default, plan\n")

        # Manual bind checks exact UUID & workspace root
        pid = os.getpid()
        proc = sessions.process(pid)
        live_record = {
            "agent": "antigravity",
            "run": "bind-run-1",
            "pid": pid,
            "start": proc["start"],
            "boot": sessions.boot_id(),
            "cwd": str(self.workspace),
            "home": str(self.agy_home),
            "args": [],
        }
        sessions.save("bind01", live_record)
        tab = {"id": "bind01", "type": "antigravity", "cwd": str(self.workspace)}
        with patch.object(restart, "_pane", return_value={"pid": pid}), patch.object(
            restart, "_foreground", return_value={"pid": pid, "agent": "antigravity"}
        ), patch.object(restart, "_record", return_value=dict(live_record)), patch.object(
            restart, "_inspect", return_value={"ready": True, "sessionId": conv_id}
        ):
            bound = restart.bind("bind01", tab, conv_id)
            self.assertEqual(bound["sessionId"], conv_id)
            self.assertEqual(sessions.load("bind01")["session_id"], conv_id)

    def test_antigravity_lookup_scroll_and_updates_contract(self):
        conv_id = str(uuid.uuid4())
        uri = self.workspace.resolve().as_uri()
        _init_summary_db(
            self.agy_home / "conversation_summaries.db",
            [(conv_id, "Lookup target", [uri], "", "2026-11-18T00:50:00Z")],
        )
        pb = self.agy_home / "conversations" / f"{conv_id}.pb"
        pb.parent.mkdir(parents=True)
        pb.write_bytes(b"\x0a\x04test")

        with patch.dict(os.environ, {"ANTIGRAVITY_CLI_HOME": str(self.agy_home)}), patch.object(
            config, "ROOTS", [str((self.root / "workspace").resolve())]
        ), patch.object(config, "ANTIGRAVITY_OK", True), patch.object(
            store, "list_tabs", return_value=[]
        ), patch.object(tmux_mgr, "list_sessions", return_value=[]):
            res = terminal_lookup.inspect(conv_id, main.safe_resolve)
            self.assertEqual(len(res["matches"]), 1)
            self.assertEqual(res["matches"][0]["agent"], "antigravity")
            self.assertEqual(res["matches"][0]["nativeId"], conv_id)
            self.assertEqual(res["matches"][0]["action"], "import")

        # Alternate-screen SGR wheel routing for agy
        tmux_calls = []

        def fake_tmux(cmd):
            tmux_calls.append(cmd)
            out = "1\t\tagy\t24\t/dev/pts/9\n" if cmd[0] == "display-message" else ""
            return type("R", (), {"returncode": 0, "stdout": out})()

        with patch.object(tmux_mgr, "_tmux", side_effect=fake_tmux):
            self.assertTrue(tmux_mgr.scroll_session("agy01", -6, row=12))
            send_cmd = next(c for c in tmux_calls if c[0] == "send-keys")
            self.assertIn("\x1b[<64;1;12M", send_cmd[-1])

        # Updates overview includes Antigravity cleanly with updatable=False and no network calls
        fake_agy = self.root / "agy-bin"
        fake_agy.write_text(f"#!{sys.executable}\nprint('agy version 1.5.10')\n")
        fake_agy.chmod(0o755)
        with patch.object(config, "ANTIGRAVITY_BIN", str(fake_agy)), patch.object(
            config, "AGENT_UPDATE_DIR", self.root / "updates"
        ), patch.object(config, "TERMINAL_LAUNCHER_DIR", self.root / "launchers"):
            data = agent_updates.overview()
            agy_item = next(item for item in data["agents"] if item["agent"] == "antigravity")
            self.assertFalse(agy_item["canUpdate"])
            self.assertEqual(agy_item["installed"], "1.5.10")
            self.assertIn("agy update", agy_item["note"])

    def test_v135_filesystem_symlink_and_nofollow_hardening(self):
        outside_file = self.root / "secret.txt"
        outside_file.write_text("do-not-touch", encoding="utf-8")
        escape_link = self.workspace / "escape-link"
        escape_link.symlink_to(outside_file)
        dangling_link = self.workspace / "dangling-link"
        dangling_link.symlink_to(self.root / "nonexistent-target")

        with patch.object(config, "ROOTS", [str(self.workspace.resolve())]):
            # Touching an existing/dangling symlink must fail closed instead of creating outside target
            req_touch = Mock(json=AsyncMock(return_value={"parent": str(self.workspace), "name": "dangling-link"}))
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(main.fs_touch(req_touch, None))
            self.assertEqual(exc.exception.status_code, 400)
            self.assertFalse((self.root / "nonexistent-target").exists())

            # Deleting an in-tree symlink removes the link itself without touching outside target
            req_del = Mock(json=AsyncMock(return_value={"path": str(escape_link)}))
            asyncio.run(main.fs_delete(req_del, None))
            self.assertFalse(escape_link.exists())
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "do-not-touch")

            # Deleting the workspace root itself is refused
            req_root = Mock(json=AsyncMock(return_value={"path": str(self.workspace)}))
            with self.assertRaises(HTTPException) as root_exc:
                asyncio.run(main.fs_delete(req_root, None))
            self.assertEqual(root_exc.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
