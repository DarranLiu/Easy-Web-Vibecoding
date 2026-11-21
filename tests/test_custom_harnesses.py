import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from backend import (
    agent_sessions as sessions,
    config,
    custom_harnesses,
    main,
    store,
    terminal_launch,
    terminal_lookup,
    terminal_restart as restart,
    tmux_mgr,
)


class CustomHarnessTests(unittest.TestCase):
    def setUp(self):
        self.prev_umask = os.umask(0o022)
        self.addCleanup(os.umask, self.prev_umask)
        self.temp = tempfile.TemporaryDirectory(prefix="webcc-harness-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.store_file = self.root / "tabs.json"
        self.harness_file = self.root / "harnesses" / "custom-harnesses.json"
        self.workspace = self.root / "workspace" / "demo"
        self.workspace.mkdir(parents=True)

        for target, attr, val in (
            (config, "AGENT_RUNTIME_DIR", self.runtime),
            (config, "ROOTS", [str((self.root / "workspace").resolve())]),
            (store, "STORE", self.store_file),
        ):
            p = patch.object(target, attr, val)
            p.start()
            self.addCleanup(p.stop)
        p_env = patch.dict(os.environ, {"CC_WEB_CUSTOM_HARNESSES": str(self.harness_file)})
        p_env.start()
        self.addCleanup(p_env.stop)

    def test_crud_private_permissions_and_symlink_rejection(self):
        created = custom_harnesses.create_harness({
            "name": "Aider Pro",
            "command": "AIDER_DARK_MODE=1 aider --architect",
            "continueCommand": "--restore-chat-history",
            "resumeTemplate": "--chat-history-file .aider.{id}.md --config '{\"stream\":true}'",
            "altScroll": True,
            "quickCommands": "/architect 架构, /clear 清空\n/tokens 用量",
        })
        self.assertTrue(custom_harnesses.is_custom(created["id"]))
        self.assertEqual(self.harness_file.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.harness_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            created["quickCommands"],
            [
                {"command": "/architect", "label": "架构"},
                {"command": "/clear", "label": "清空"},
                {"command": "/tokens", "label": "用量"},
            ],
        )

        # JSON braces alongside {id} expand cleanly without KeyError
        expr = custom_harnesses.build_resume_expression(created, "run-2026:01")
        self.assertEqual(
            expr,
            "AIDER_DARK_MODE=1 aider --architect --chat-history-file .aider.run-2026:01.md --config '{\"stream\":true}'",
        )

        # Update & delete
        updated = custom_harnesses.update_harness(created["id"], {
            "name": "Aider Lite",
            "command": "aider --mini",
        })
        self.assertEqual(updated["name"], "Aider Lite")
        self.assertEqual(main.get_config(None)["harnesses"][0]["name"], "Aider Lite")

        custom_harnesses.delete_harness(created["id"])
        self.assertEqual(custom_harnesses.list_harnesses(), [])

        # Symlink target is rejected
        outside = self.root / "outside.json"
        outside.write_text("[]", encoding="utf-8")
        self.harness_file.unlink()
        self.harness_file.symlink_to(outside)
        with self.assertRaises(custom_harnesses.HarnessError):
            custom_harnesses.list_harnesses()

    def test_validation_rejects_newlines_bad_syntax_missing_placeholder_and_injection_ids(self):
        for bad in (
            {"name": "", "command": "aider"},
            {"name": "Aider", "command": ""},
            {"name": "Aider", "command": "aider\nrm -rf /"},
            {"name": "Aider", "command": "aider 'unclosed"},
            {"name": "Aider", "command": "aider", "resumeTemplate": "--resume-without-placeholder"},
        ):
            with self.subTest(bad=bad), self.assertRaises(custom_harnesses.HarnessError):
                custom_harnesses.validate_payload(bad)

        for unsafe_id in ("", "$(id)", "abc;ls", "../etc", "a b", "x" * 65, ".hidden"):
            with self.subTest(unsafe_id=unsafe_id):
                self.assertIsNone(custom_harnesses.valid_session_id(unsafe_id))

    def test_subshell_launch_passes_env_and_keeps_interactive_shell_alive_after_exit(self):
        home = self.root / "shell-home"
        home.mkdir()
        (home / ".hushlogin").touch()
        agent_script = self.root / "my-harness"
        agent_script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "print(json.dumps({'foo': os.environ.get('FOO'), 'argv': sys.argv[1:]}))\n"
            "sys.exit(2)\n"
        )
        agent_script.chmod(0o700)

        harness = custom_harnesses.create_harness({
            "name": "My Harness",
            "command": f"FOO=bar_val {agent_script} --new",
            "continueCommand": "--continue",
        })
        with patch.object(config, "TERMINAL_LAUNCHER_DIR", self.root / "launchers"), patch.dict(
            os.environ, {"HOME": str(home), "BASH_ENV": "", "ENV": ""}
        ):
            launch_cont = custom_harnesses.build_launch_command(harness, "continue")
            env = {**os.environ, **terminal_launch.session_environment()}
            script = f"{launch_cont}\necho AFTER_HARNESS_EXIT\ntrue\n"
            for shell in ("bash", "sh"):
                with self.subTest(shell=shell):
                    res = subprocess.run([shell, "-ic", script], env=env, capture_output=True, text=True, timeout=8)
                    self.assertEqual(res.returncode, 0, res.stderr)
                    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
                    self.assertEqual(json.loads(lines[0]), {"foo": "bar_val", "argv": ["--new", "--continue"]})
                    self.assertEqual(lines[1], "AFTER_HARNESS_EXIT")

    def test_session_lifecycle_preset_deletion_bind_restart_lookup_and_alt_scroll(self):
        harness = custom_harnesses.create_harness({
            "name": "Qwen Agent",
            "command": "qwen-code --auto",
            "continueCommand": "--continue",
            "resumeTemplate": "--resume {id}",
            "altScroll": True,
            "quickCommands": "/help 帮助",
        })
        started = []

        def fake_start(sid, cwd, cmd, opts):
            started.append((sid, cwd, cmd, opts))
            return f"cc_{sid}"

        req = Mock(json=AsyncMock(return_value={"cwd": str(self.workspace), "type": harness["id"], "mode": "continue"}))
        with patch.object(tmux_mgr, "start_session", side_effect=fake_start), patch.object(
            config, "TERMINAL_LAUNCHER_DIR", self.root / "launchers"
        ):
            created_tab = asyncio.run(main.create_session(req, None))

        sid = created_tab["id"]
        self.assertEqual(created_tab["harnessName"], "Qwen Agent")
        self.assertEqual(started[0][3]["alt_scroll"], 1)
        self.assertIn("qwen-code --auto --continue", started[0][2])

        # Even if preset is deleted later, tab snapshot preserves name, bind, and restart!
        custom_harnesses.delete_harness(harness["id"])
        serialized = main._serialize({})[0]
        self.assertEqual(serialized["harnessName"], "Qwen Agent")
        self.assertTrue(serialized["hasResumeTemplate"])

        # Unbound identity returns window ID cc_<sid>
        with patch.object(tmux_mgr, "session_exists", return_value=False), patch.object(
            tmux_mgr, "list_sessions", return_value=[]
        ):
            ident_unbound = terminal_lookup.copy_identity(sid, store.get_tab(sid), main.safe_resolve)
            self.assertEqual(ident_unbound, {"id": sid, "value": f"cc_{sid}", "kind": "window", "state": "stopped"})

            # Inspect -> Bind -> Copy native ID -> Restart -> Lookup by bound ID
            preview = main.inspect_restart(sid, None)
            self.assertFalse(preview["ready"])
            self.assertTrue(preview["canBind"])

            bind_req = Mock(json=AsyncMock(return_value={"sessionId": "qwen_run:42"}))
            bound_preview = asyncio.run(main.bind_restart(sid, bind_req, None))
            self.assertTrue(bound_preview["ready"])
            self.assertEqual(bound_preview["sessionId"], "qwen_run:42")

            ident_bound = terminal_lookup.copy_identity(sid, store.get_tab(sid), main.safe_resolve)
            self.assertEqual(ident_bound["kind"], "native")
            self.assertEqual(ident_bound["value"], "qwen_run:42")

            found = terminal_lookup.inspect("qwen_run:42", main.safe_resolve)
            self.assertEqual(len(found["matches"]), 1)
            self.assertEqual(found["matches"][0]["id"], sid)
            self.assertEqual(found["matches"][0]["action"], "resume")

            with patch.object(tmux_mgr, "start_session", side_effect=fake_start), patch.object(
                config, "TERMINAL_LAUNCHER_DIR", self.root / "launchers"
            ):
                restart_req = Mock(json=AsyncMock(return_value={
                    "confirmed": True,
                    "requestId": str(uuid.uuid4()),
                    "expected": bound_preview["expected"],
                }))
                resumed = asyncio.run(main.restart_session(sid, restart_req, None))
                self.assertTrue(resumed["resumed"])
                self.assertIn("qwen-code --auto --resume qwen_run:42", started[-1][2])

        # Alternate-screen SGR wheel routing via @alt_scroll=1 for arbitrary custom process name
        tmux_calls = []

        def fake_tmux(cmd):
            tmux_calls.append(cmd)
            out = "1\t\tpython3\t24\t/dev/pts/8\t1\n" if cmd[0] == "display-message" else ""
            return type("R", (), {"returncode": 0, "stdout": out})()

        with patch.object(tmux_mgr, "_tmux", side_effect=fake_tmux):
            self.assertTrue(tmux_mgr.scroll_session(f"cc_{sid}", -6, row=10))
            send_cmd = next(c for c in tmux_calls if c[0] == "send-keys")
            self.assertIn("\x1b[<64;1;10M", send_cmd[-1])

    def test_harness_routes_require_authentication(self):
        paths = {"/api/harnesses", "/api/harnesses/{hid}"}
        routes = [r for r in main.app.routes if getattr(r, "path", "") in paths]
        self.assertTrue(routes)
        for route in routes:
            self.assertIn(main.require_auth, [dep.call for dep in route.dependant.dependencies])


if __name__ == "__main__":
    unittest.main()
