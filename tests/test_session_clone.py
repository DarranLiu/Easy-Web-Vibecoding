import asyncio
import json
import os
from pathlib import Path
import shlex
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

from backend import (
    agent_sessions as sessions,
    config,
    custom_harnesses,
    main,
    session_clone,
    store,
    terminal_launch,
    terminal_restart as restart,
    tmux_mgr,
)


class SessionCloneTests(unittest.TestCase):
    def setUp(self):
        self.prev_umask = os.umask(0o022)
        self.addCleanup(os.umask, self.prev_umask)
        self.temp = tempfile.TemporaryDirectory(prefix="webcc-clone-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.uploads = self.root / "workspace" / ".cc-web-uploads"
        self.store_file = self.root / "tabs.json"
        self.harness_file = self.root / "harnesses" / "custom-harnesses.json"
        self.project = self.root / "workspace" / "project-alpha"
        self.project.mkdir(parents=True)

        for target, attr, val in (
            (config, "AGENT_RUNTIME_DIR", self.runtime),
            (config, "ROOTS", [str((self.root / "workspace").resolve())]),
            (config, "REFERENCE_UPLOAD_DIR", self.uploads),
            (config, "TERMINAL_LAUNCHER_DIR", self.root / "launchers"),
            (config, "CLAUDE_OK", True),
            (config, "CODEX_OK", True),
            (config, "ANTIGRAVITY_OK", True),
            (config, "OPENCODE_OK", True),
            (store, "STORE", self.store_file),
        ):
            p = patch.object(target, attr, val)
            p.start()
            self.addCleanup(p.stop)
        p_env = patch.dict(os.environ, {"CC_WEB_CUSTOM_HARNESSES": str(self.harness_file)})
        p_env.start()
        self.addCleanup(p_env.stop)

    def test_codex_to_antigravity_and_custom_harness_clone_preserves_cwd_and_exports_history(self):
        codex_uuid = str(uuid.uuid4())
        codex_home = self.root / "codex-home"
        rollout = codex_home / "sessions" / "2026" / "11" / f"rollout-20261118-{codex_uuid}.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text(
            "\n".join([
                json.dumps({"type": "session_meta", "payload": {"id": codex_uuid, "cwd": str(self.project)}}),
                json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "Implement feature X in project-alpha"}],
                    },
                }),
                json.dumps({
                    "type": "response_item",
                    "payload": {"type": "function_call", "name": "edit_file"},
                }),
                json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Feature X backend module is ready."}],
                    },
                }),
            ]) + "\n",
            encoding="utf-8",
        )

        src_tab = {
            "id": "src001",
            "name": "Alpha Codex",
            "cwd": str(self.project),
            "type": "codex",
            "mode": "new",
            "created": "2026-11-18T10:00:00",
        }
        store.add_tab(src_tab)
        sessions.save("src001", {
            "agent": "codex",
            "session_id": codex_uuid,
            "cwd": str(self.project),
            "home": str(codex_home),
            "transcript": str(rollout),
        })

        # Add a custom harness with {prompt} template too
        custom = custom_harnesses.create_harness({
            "name": "Aider Clone Target",
            "command": "aider --architect",
            "promptTemplate": "--message {prompt}",
        })

        def fake_tmux(cmd):
            if cmd[0] == "capture-pane":
                return type("R", (), {"returncode": 0, "stdout": "\x1b[32mPASS\x1b[0m unit tests\n"})()
            return type("R", (), {"returncode": 0, "stdout": ""})()

        started = []

        def fake_start(sid, cwd, launch_cmd, opts):
            started.append((sid, cwd, launch_cmd, opts))
            return f"cc_{sid}"

        with patch.object(tmux_mgr, "session_exists", side_effect=lambda name: name.lstrip("=") == "cc_src001"), patch.object(
            restart, "_existing_pane", return_value=None
        ), patch.object(tmux_mgr, "_tmux", side_effect=fake_tmux), patch.object(
            tmux_mgr, "start_session", side_effect=fake_start
        ):
            preview = session_clone.inspect_source("src001", src_tab, main.safe_resolve)
            self.assertEqual(preview["cwd"], str(self.project.resolve()))
            self.assertEqual(preview["nativeSessionId"], codex_uuid)
            self.assertTrue(preview["hasTranscript"])

            # 1) Clone Codex -> Antigravity
            cloned_agy = session_clone.clone_session(
                "src001",
                src_tab,
                {"targetType": "antigravity", "autoSync": True, "note": "继续完成前端部分"},
                main.safe_resolve,
            )
            self.assertEqual(cloned_agy["cwd"], str(self.project.resolve()))
            self.assertEqual(cloned_agy["type"], "antigravity")
            self.assertEqual(cloned_agy["clonedFrom"]["sessionId"], codex_uuid)

            handoff_file = Path(cloned_agy["handoffFile"])
            self.assertTrue(handoff_file.is_file())
            self.assertEqual(handoff_file.stat().st_mode & 0o777, 0o600)
            md = handoff_file.read_text(encoding="utf-8")
            self.assertIn(codex_uuid, md)
            self.assertIn("Implement feature X in project-alpha", md)
            self.assertIn("Feature X backend module is ready.", md)
            self.assertIn("PASS unit tests", md)

            _, agy_cwd, agy_cmd, _ = started[-1]
            self.assertEqual(agy_cwd, str(self.project.resolve()))
            self.assertIn("_cc_web_antigravity --prompt-interactive ", agy_cmd)
            self.assertIn("继续完成前端部分", agy_cmd)

            # Verify interactive() treats cloned launch args as interactive, AND resume_arguments() strips the clone prompt!
            agy_tail = shlex.split(agy_cmd.split("; _cc_web_antigravity ", 1)[1])
            self.assertTrue(sessions.interactive("antigravity", agy_tail))
            resumed = restart.resume_arguments({
                "agent": "antigravity",
                "session_id": str(uuid.uuid4()),
                "args": [*agy_tail, "--mode", "plan"],
            })
            self.assertEqual(resumed, ["--mode", "plan", "--conversation", resumed[-1]])
            self.assertNotIn("--prompt-interactive", resumed)

            # 2) Clone Codex -> Custom Harness with {prompt}
            cloned_custom = session_clone.clone_session(
                "src001",
                src_tab,
                {"targetType": custom["id"], "autoSync": True},
                main.safe_resolve,
            )
            self.assertEqual(cloned_custom["cwd"], str(self.project.resolve()))
            self.assertEqual(cloned_custom["harnessName"], "Aider Clone Target")
            _, cust_cwd, cust_cmd, _ = started[-1]
            self.assertEqual(cust_cwd, str(self.project.resolve()))
            self.assertIn("aider --architect --message ", cust_cmd)

            # 3) Clone -> Claude & OpenCode native prompt flags
            for target_agent, expected_flag in (
                ("claude", "_cc_web_claude -- "),
                ("codex", "_cc_web_codex -- "),
                ("opencode", "_cc_web_opencode --port 0 --hostname 127.0.0.1 --prompt "),
            ):
                with self.subTest(target_agent=target_agent):
                    session_clone.clone_session(
                        "src001",
                        src_tab,
                        {"targetType": target_agent, "autoSync": True},
                        main.safe_resolve,
                    )
                    self.assertIn(expected_flag, started[-1][2])

    def test_antigravity_and_claude_transcript_extractors(self):
        agy_t = self.root / "agy-transcript.jsonl"
        agy_t.write_text(
            "\n".join([
                json.dumps({"type": "USER_INPUT", "content": "Add clone icon"}),
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "content": "Added clone icon and backend handoff.",
                    "tool_calls": [{"name": "write_file"}],
                }),
            ]) + "\n",
            encoding="utf-8",
        )
        agy_turns = session_clone._extract_antigravity_turns(agy_t)
        self.assertTrue(any("Add clone icon" in t for t in agy_turns))
        self.assertTrue(any("write_file" in t for t in agy_turns))

        claude_t = self.root / "claude-transcript.jsonl"
        claude_t.write_text(
            "\n".join([
                json.dumps({"type": "user", "message": {"content": "Check tests"}}),
                json.dumps({
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "text", "text": "All tests pass."},
                            {"type": "tool_use", "name": "Bash"},
                        ]
                    },
                }),
            ]) + "\n",
            encoding="utf-8",
        )
        claude_turns = session_clone._extract_claude_turns(claude_t)
        self.assertTrue(any("Check tests" in t for t in claude_turns))
        self.assertTrue(any("All tests pass." in t for t in claude_turns))

    def test_clone_routes_require_authentication(self):
        routes = [r for r in main.app.routes if getattr(r, "path", "") == "/api/sessions/{sid}/clone"]
        self.assertTrue(routes)
        for route in routes:
            self.assertIn(main.require_auth, [dep.call for dep in route.dependant.dependencies])


if __name__ == "__main__":
    unittest.main()
