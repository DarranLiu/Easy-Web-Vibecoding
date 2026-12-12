import asyncio
import fcntl
import io
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, UploadFile
from backend import store, main, tmux_mgr


def _writer(path, key, start):
    store.STORE = Path(path)
    start.wait(5)
    for i in range(25):
        store.update_tab(key, name=str(i))


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        replacement = patch.object(store, "STORE", Path(directory.name) / "tabs.json")
        replacement.start()
        self.addCleanup(replacement.stop)
        for sid in ["a", "b"]:
            store.add_tab({"id": sid})

    def test_bad_read_never_replaces_store(self):
        before = store.STORE.read_bytes()
        with patch.object(Path, "read_text", side_effect=OSError):
            with self.assertRaises(store.StoreUnavailable):
                store.add_tab({"id": "c"})
        self.assertEqual(store.STORE.read_bytes(), before)
        for invalid in ["{", "null", "{}", "[null]", '[{"name": "lost"}]',
                        '[{"id":" "}]', '[{"id":"a"},{"id":"a"}]']:
            store.STORE.write_text(invalid)
            with self.assertRaises(store.StoreUnavailable):
                store.remove_tab("a")
            self.assertEqual(store.STORE.read_text(), invalid)

    def test_launch_is_not_partially_adopted_by_concurrent_discovery(self):
        live = {"new001": {"cwd": "", "mode": "", "created": ""}}
        tab = {"id": "new001", "type": "shell", "cwd": "/work", "clonedFrom": {"id": "a"}}

        def launch(*args):
            main._adopt_orphans(live)
            self.assertIsNone(store.get_tab("new001"))

        with patch.object(main.config, "AGENT_RUNTIME_DIR", store.STORE.parent), \
                patch.object(tmux_mgr, "session_exists", side_effect=lambda name: name.startswith("=")), \
                patch.object(tmux_mgr, "start_session", side_effect=launch):
            tmux_mgr.launch_tab(tab, "", {})
            main._adopt_orphans(live)
        self.assertEqual(store.get_tab("new001"), tab)

    def test_discovery_ignores_stale_live_record_but_adopts_existing_session(self):
        info = {"cwd": "/work", "mode": "new", "created": "", "type": "shell"}
        with patch.object(main.config, "AGENT_RUNTIME_DIR", store.STORE.parent), \
                patch.object(tmux_mgr, "session_exists", side_effect=lambda name: name == "=cc_still"):
            main._adopt_orphans({"gone": info, "still": info})
        self.assertIsNone(store.get_tab("gone"))
        self.assertEqual(store.get_tab("still")["cwd"], "/work")

    def test_bad_manifest_or_duplicate_id_never_creates_another_live_terminal(self):
        with patch.object(main.config, "AGENT_RUNTIME_DIR", store.STORE.parent), \
                patch.object(tmux_mgr, "session_exists", return_value=True), \
                patch.object(tmux_mgr, "start_session") as launch:
            for sid in ("a", "running"):
                with self.assertRaises(RuntimeError):
                    tmux_mgr.launch_tab({"id": sid, "cwd": "/work"}, "", {})
            store.STORE.write_text("{")
            with self.assertRaises(store.StoreUnavailable):
                tmux_mgr.launch_tab({"id": "new001", "cwd": "/work"}, "", {})
            launch.assert_not_called()

    def test_independent_writers_preserve_both_edits(self):
        context = multiprocessing.get_context("spawn")
        gate = context.Barrier(2)
        children = [context.Process(target=_writer, args=(store.STORE, sid, gate)) for sid in ("a", "b")]
        for child in children:
            child.start()
        try:
            for child in children:
                child.join(15)
                self.assertEqual(child.exitcode, 0)
        finally:
            for child in children:
                if child.is_alive():
                    child.terminate()
                    child.join()
        self.assertEqual(json.loads(store.STORE.read_bytes()), [
            {"id": "a", "name": "24"}, {"id": "b", "name": "24"}])
        self.assertEqual(store.STORE.stat().st_mode & 0o777, 0o600)

    def test_failed_replace_does_not_publish_partial_metadata(self):
        before = store.STORE.read_bytes()
        with patch.object(os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                store.update_tab("a", name="x")
        self.assertEqual(store.STORE.read_bytes(), before)
        self.assertFalse(list(store.STORE.parent.glob(".tabs.json.*")))


class UploadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        p = patch.object(main, "safe_resolve", return_value=self.root)
        p.start()
        self.addCleanup(p.stop)

    async def upload(self, data=b"sample"):
        return await main.fs_upload(str(self.root), UploadFile(io.BytesIO(data), filename="note.txt"))

    async def test_existing_name_and_concurrent_same_name(self):
        results = await asyncio.gather(self.upload(b"first"), self.upload(b"second"), return_exceptions=True)
        self.assertEqual([r.status_code for r in results if isinstance(r, HTTPException)], [409])
        target = self.root / "note.txt"
        saved = target.read_bytes()
        self.assertIn(saved, [b"first", b"second"])
        with self.assertRaises(HTTPException) as error:
            await self.upload(b"third")
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(target.read_bytes(), saved)
        self.assertEqual(list(self.root.iterdir()), [target])

    async def test_copy_error_cleans_only_temporary_file(self):
        def incomplete(source, out):
            out.write(b"part")
            raise OSError("disk full")

        with patch.object(main.shutil, "copyfileobj", incomplete):
            with self.assertRaises(HTTPException) as error:
                await self.upload()
        self.assertEqual(error.exception.status_code, 500)
        self.assertFalse(list(self.root.iterdir()))

    async def test_images_are_private_and_conflicts_do_not_overwrite(self):
        def upload(data):
            return main.term_image(str(self.root), UploadFile(io.BytesIO(data), filename="note.png"))

        directory = self.root / ".cc-web-images"
        directory.mkdir()
        directory.chmod(0o755)
        with patch.object(main, "datetime") as clock, patch.object(main.secrets, "token_hex", return_value="test"):
            clock.now.return_value.strftime.return_value = "20260101-120000"
            info = upload(b"original")
            with self.assertRaises(HTTPException) as conflict:
                upload(b"duplicate")
        self.assertEqual(conflict.exception.status_code, 409)
        target = Path(info["path"])
        self.assertEqual(target.parent, directory)
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(directory.iterdir()), [target])

    async def test_existing_broken_link_is_still_a_name_conflict(self):
        dest = self.root / "note.txt"
        dest.symlink_to("missing.txt")
        with self.assertRaises(HTTPException) as conflict:
            await self.upload()
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertTrue(dest.is_symlink())
        self.assertFalse(dest.exists())

    async def test_slow_copy_keeps_event_loop_free_and_does_not_clobber_racing_create(self):
        started, release = threading.Event(), threading.Event()
        def delayed(source, out):
            started.set()
            if not release.wait(3):
                raise OSError("timeout")
            out.write(source.read())

        with patch.object(main.shutil, "copyfileobj", delayed):
            task = asyncio.create_task(self.upload())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertFalse(task.done())
                target = self.root / "note.txt"
                self.assertFalse(target.exists())
                target.write_bytes(b"other")
            finally:
                release.set()
            with self.assertRaises(HTTPException) as error:
                await task
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(target.read_bytes(), b"other")


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_filesystem_and_layout_mutations_are_not_on_the_websocket_thread(self):
        loop_thread = threading.get_ident()
        request = AsyncMock()
        request.json.return_value = {"path": "/workspace/demo", "ids": []}
        checks = [
            (main, "_fs_delete", main.fs_delete, (request,)),
            (main, "_fs_touch", main.fs_touch, (request,)),
            (main.workspaces, "device_layout", main.save_device_layout, ("desktop_test", request)),
            (main.workspaces, "update", main.workspace_update, ("demo", request)),
            (main.completion_notifications, "acknowledge", main.completion_ack, (request,)),
        ]
        for obj, name, endpoint, args in checks:
            calls = []
            with self.subTest(name=name), patch.object(store, "list_tabs", return_value=[]), \
                    patch.object(obj, name, side_effect=lambda *args: calls.append(threading.get_ident())):
                await endpoint(*args)
                self.assertEqual(len(calls), 1)
                self.assertNotEqual(calls[0], loop_thread)


class HistoryTests(unittest.TestCase):
    def test_snapshot_and_clipboard_observers_do_not_interrupt_input_or_overlap_a_restart(self):
        sid = "acb134"
        tab = {"id": sid, "type": "shell", "cwd": "/work"}
        calls = []

        def inspect_pane(current):
            self.assertEqual(current, sid)
            self.assertFalse(main.terminal_restart.is_mutating(sid))
            with self.assertRaises(BlockingIOError), main.agent_sessions.lock(sid, "operation", blocking=False):
                self.fail("management operation overlapped a snapshot")
            with self.assertRaises(BlockingIOError), main.agent_sessions.observe_operation(sid):
                self.fail("another observer wrote during a snapshot")
            calls.append(current)
            return None

        with tempfile.TemporaryDirectory() as tmp, patch.object(main.config, "AGENT_RUNTIME_DIR", Path(tmp)), \
                patch.object(tmux_mgr, "list_sessions", return_value=[tab]), \
                patch.object(store, "list_tabs", return_value=[tab]), \
                patch.object(main.terminal_restart, "_existing_pane", side_effect=inspect_pane):
            main.terminal_restart.snapshot_existing()
            main.terminal_lookup.copy_identity(sid, tab, Path)
            self.assertEqual(calls, [sid, sid])
            with main.agent_sessions.lock(sid, "operation"):
                self.assertTrue(main.terminal_restart.is_mutating(sid))
                main.terminal_restart.snapshot_existing()
                with self.assertRaises(main.terminal_restart.RestartError):
                    main.terminal_lookup.copy_identity(sid, tab, Path)
            self.assertEqual(calls, [sid, sid])

    def test_other_readers_do_not_mask_a_real_exclusive_restart(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(main.config, "AGENT_RUNTIME_DIR", Path(tmp)):
            with (Path(tmp) / "ab163f.operation.lock").open("w") as fd:
                fcntl.flock(fd, fcntl.LOCK_SH)
                self.assertFalse(main.terminal_restart.is_mutating("ab163f"))
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.assertTrue(main.terminal_restart.is_mutating("ab163f"))
            self.assertFalse(main.terminal_restart.is_mutating("ab163f"))

    def test_first_input_only_dismisses_exclusive_history(self):
        for value, explicit, expect, cancelled in [
                ((False, 1), False, True, False), ((True, 1), False, True, True),
                ((True, 2), False, False, False), ((True, 2), True, True, True),
                (None, False, False, False)]:
            with self.subTest(value=value, explicit=explicit), \
                    patch.object(tmux_mgr, "history_state", return_value=value), \
                    patch.object(tmux_mgr, "exit_copy_mode", return_value=True) as leave:
                self.assertEqual(tmux_mgr.resume_history("cc_test", explicit), expect)
                self.assertEqual(leave.called, cancelled)

class FullscreenWheelTests(unittest.TestCase):
    def test_mouse_reporting_codex_targets_transcript_and_drops_old_remainder(self):
        state = tmux_mgr.ScrollState()
        for lines, row, steps, button in [(-1, 1, 1, 64), (-3, 14, 3, 64), (3, 7, 3, 65), (999, 2, 200, 65)]:
            with self.subTest(lines=lines, row=row), patch.object(tmux_mgr, "_tmux") as tmux:
                tmux.return_value.returncode = 0
                tmux.return_value.stdout = "1\t\tcodex\t14\t/dev/pts/999\t\t1\n"
                state.wheel_steps(("cc_demo", 14), -2)
                self.assertTrue(tmux_mgr.scroll_session("cc_demo", lines, state, row, codex_only=True))
                self.assertEqual(tmux.call_count, 2)
                self.assertEqual(tmux.call_args.args[0], ["send-keys", "-t", "cc_demo", "-l", "--",
                                                         f"\x1b[<{button};1;2M" * steps])
                self.assertEqual(state.remainder, 0)

    def test_stale_mouse_snapshot_never_scrolls_new_foreground_app(self):
        for program, alt, mode, mouse in [("bash", 0, "", 0), ("vim", 1, "", 1), ("claude", 1, "", 1),
                                          ("codex", 1, "copy-mode", 1), ("codex", 0, "", 1), ("codex", 1, "", 0)]:
            with self.subTest(program=program, mode=mode, mouse=mouse), patch.object(tmux_mgr, "_tmux") as tmux:
                tmux.return_value.returncode = 0
                tmux.return_value.stdout = f"{alt}\t{mode}\t{program}\t24\t/dev/pts/999\t\t{mouse}\n"
                self.assertFalse(tmux_mgr.scroll_session("cc_demo", -3, codex_only=True))
                self.assertEqual(tmux.call_count, 1)

    def test_only_new_fullscreen_codex_sessions_request_mouse(self):
        for kind, inline in [("codex", 1), ("codex", 0), ("shell", 0), ("claude", 0), ("antigravity", 0)]:
            with self.subTest(kind=kind, inline=inline), patch.object(tmux_mgr, "_tmux") as tmux, \
                    patch.object(tmux_mgr, "session_exists", return_value=False), \
                    patch.object(tmux_mgr.terminal_launch, "session_environment", return_value={}):
                tmux.return_value.returncode = 0
                tmux_mgr.start_session("demo", "/work", "start demo", {"type": kind, "web_scrollback": inline})
                calls = [call.args[0] for call in tmux.call_args_list]
                setting = ["set-option", "-t", "cc_demo", "mouse", "on"]
                self.assertEqual([call for call in calls if "mouse" in call],
                                 [setting] if kind == "codex" and not inline else [])
                if setting in calls:
                    self.assertLess(calls.index(setting), next(i for i, c in enumerate(calls) if c[0] == "send-keys"))

    def test_wheel_hint_requires_live_foreground_and_fullscreen(self):
        with patch.object(tmux_mgr, "_tmux") as tmux:
            tmux.return_value.returncode = 0
            tmux.return_value.stdout = "".join(
                f"cc_{i}\t/work\tnew\t2026-05-01\tcodex\t1\t0\t{alt}\t{mouse}\n"
                for i, (alt, mouse) in enumerate([(1, 1), (0, 1), (1, 0), (0, 0)]))
            self.assertEqual([s["codexWheel"] for s in tmux_mgr.list_sessions()], [True, False, False, False])
            self.assertIn("#{pane_current_command}", tmux.call_args.args[0][-1])
