import asyncio
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import WebSocketDisconnect
from backend import main
from backend.terminal_flow import OutputWindow, WideCellRefresh, WINDOW_BYTES


class WideCellTests(unittest.IsolatedAsyncioTestCase):
    packet = "\x1b[7m料\x1b(B\x1b[m\b\x1b[1K\x1b[C".encode()

    async def test_broken_wrap_in_fragmented_output_coalesces_into_one_redraw(self):
        done = asyncio.Event()
        loop = asyncio.get_running_loop()
        calls = []

        def refresh():
            calls.append(True)
            loop.call_soon_threadsafe(done.set)

        view = WideCellRefresh(refresh)
        try:
            for byte in self.packet:
                view.observe(bytes([byte]))
            for i in range(len(self.packet) + 1):
                view.observe(b"A" * 48 + self.packet[:i])
                view.observe(self.packet[i:] + b"B" * 48)
            await asyncio.wait_for(done.wait(), 2)
            self.assertEqual(calls, [True])
        finally:
            await view.close()

    async def test_normal_output_is_ignored_and_disconnect_cancels_queued_refresh(self):
        view = WideCellRefresh(lambda: self.fail("redraw after disconnect"))
        view.observe(b"data\x1b[1K\x1b[C")
        view.observe(self.packet.replace("料".encode(), b"abc"))
        view.observe("普通中文输出".encode() * 1024)
        self.assertIsNone(view._task)
        view.observe(self.packet)
        await view.close()
        self.assertTrue(view._task.cancelled())

    def test_only_the_matching_client_can_be_redrawn(self):
        with patch.object(main.tmux_mgr, "_tmux") as tmux:
            tmux.return_value.returncode = 0
            tmux.return_value.stdout = "33\t/dev/pts/1\n71\t/dev/pts/26\n99\tinvalid\n"
            self.assertTrue(main.tmux_mgr.redraw_client("cc_test", 71))
            self.assertEqual(tmux.call_args_list[0].args[0][:3], ["list-clients", "-t", "=cc_test"])
            self.assertEqual(tmux.call_args_list[1].args[0], ["refresh-client", "-t", "/dev/pts/26"])
            self.assertFalse(main.tmux_mgr.redraw_client("cc_test", 99))
            self.assertFalse(main.tmux_mgr.redraw_client("cc_test", 4))
            self.assertEqual(tmux.call_count, 4)


class OutputWindowTests(unittest.IsolatedAsyncioTestCase):
    async def test_credit_waits_for_parsed_bytes_and_resumes_losslessly(self):
        window = OutputWindow(100)
        await window.reserve(80)
        pending = asyncio.create_task(window.reserve(40))
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        window.acknowledge(10)
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        window.acknowledge(20)
        await asyncio.wait_for(pending, 1)
        self.assertEqual(window.outstanding, 90)

    async def test_invalid_ack_never_grants_credit(self):
        for value in (0, -1, True, 1.0, "1", None, 51, 10**30):
            with self.subTest(value=value):
                window = OutputWindow(100)
                await window.reserve(50)
                with self.assertRaises(ValueError):
                    window.acknowledge(value)
                self.assertEqual(window.outstanding, 50)

    async def test_duplicate_ack_and_oversized_chunk_rejected(self):
        window = OutputWindow(100)
        await window.reserve(50)
        window.acknowledge(50)
        with self.assertRaises(ValueError):
            window.acknowledge(50)
        for value in (0, 101):
            with self.assertRaises(ValueError):
                await window.reserve(value)

    async def test_disconnected_connection_can_cancel_while_waiting(self):
        window = OutputWindow(100)
        await window.reserve(100)
        task = asyncio.create_task(window.reserve(1))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(OutputWindow(100).outstanding, 0)

    async def test_input_remains_responsive_with_stalled_output_and_legacy_is_supported(self):
        for enabled in (True, False):
            with self.subTest(flow=enabled):
                await self._transport_case(enabled)

    async def test_history_and_lock_notices_never_replay_suppressed_keystrokes(self):
        for flow in ("1", "0"):
            read_fd, write_fd = os.pipe()
            incoming, state = asyncio.Queue(), asyncio.Queue()
            written, sent = asyncio.Event(), []

            class Socket:
                query_params = {"state": "1", "flow": flow}
                cookies = {}
                headers = {}
                client = None
                async def accept(self): pass
                async def close(self, **kwargs): pass
                async def send_json(self, data):
                    state.put_nowait(data)
                async def receive_text(self):
                    value = await incoming.get()
                    if value is None:
                        raise WebSocketDisconnect()
                    return json.dumps(value)

            async def write(fd, data):
                sent.append(data)
                written.set()

            async def notice(expected):
                self.assertEqual(await asyncio.wait_for(state.get(), 2),
                                 {"type": "input_state", "state": expected})

            with ExitStack() as stack:
                for obj, attr, kwargs in (
                    (main.config, "AUTH_ENABLED", {"new": False}),
                    (main.tmux_mgr, "session_exists", {"return_value": True}),
                    (main.tmux_mgr, "history_state", {"return_value": (True, 2)}),
                    (main.pty, "fork", {"return_value": (99999999, read_fd)}),
                    (main, "_set_winsize", {}), (main, "_write_pty_input", {"new": write}),
                    (main, "_client_scheme", {"return_value": "ws"}),
                    (main.presence_store, "add_ws", {}), (main.presence_store, "drop_ws", {}),
                    (main.os, "kill", {}), (main.os, "waitpid", {}),
                ):
                    stack.enter_context(patch.object(obj, attr, **kwargs))
                runtime = stack.enter_context(tempfile.TemporaryDirectory())
                stack.enter_context(patch.object(main.config, "AGENT_RUNTIME_DIR", Path(runtime)))
                resume = stack.enter_context(patch.object(main.tmux_mgr, "resume_history", side_effect=[False, True]))
                server = asyncio.create_task(main.ws_term(Socket(), "ab163f"))
                try:
                    await notice("history")
                    await incoming.put({"type": "input", "data": "\x1b[<35;1;1M"})
                    resume.assert_not_called()
                    await incoming.put({"type": "input", "data": "not delivered"})
                    await notice("shared_history")
                    self.assertFalse(resume.call_args.args[1])
                    await incoming.put({"type": "return_live"})
                    await notice("ready")
                    self.assertTrue(resume.call_args.args[1])
                    with main.agent_sessions.lock("ab163f", "operation"):
                        await incoming.put({"type": "input", "data": "blocked"})
                        await notice("locked")
                    await incoming.put({"type": "input_status"})
                    await notice("ready")
                    await incoming.put({"type": "input", "data": "new"})
                    await asyncio.wait_for(written.wait(), 2)
                    self.assertEqual(sent, [b"new"])
                    with main.agent_sessions.observe_operation("ab163f"):
                        for commit in ["你好"] + ["连续"] * 12:
                            written.clear()
                            await incoming.put({"type": "input", "data": commit})
                            await asyncio.wait_for(written.wait(), 2)
                    self.assertEqual(b"".join(sent[1:]).decode(), "你好" + "连续" * 12)
                    self.assertTrue(state.empty())
                    resume.side_effect = [True]
                    for key in ["\x1b[<64;3;2M", "\x1b[<35;3;3M", "\x1b[<65;3;3M", "first key", "next key"]:
                        written.clear()
                        await incoming.put({"type": "input", "data": key})
                        await asyncio.wait_for(written.wait(), 2)
                        self.assertEqual(sent[-1], key.encode())
                    self.assertEqual(resume.call_count, 3)
                    self.assertFalse(resume.call_args.args[1])
                finally:
                    await incoming.put(None)
                    await asyncio.wait_for(server, 2)
                    os.close(write_fd)

    async def test_input_overload_closes_explicitly_without_an_unbounded_queue(self):
        for large in (False, True):
            with self.subTest(large=large):
                read_fd, write_fd = os.pipe()
                codes = []
                class Socket:
                    query_params = {"flow": "1"}
                    cookies = {}
                    headers = {}
                    client = None
                    async def accept(self): pass
                    async def close(self, **kwargs): codes.append(kwargs.get("code"))
                    async def send_bytes(self, data): pass
                    async def receive_text(self):
                        return json.dumps({"type": "input", "data": "x" * (9 * 1024 * 1024 if large else 1)})
                with ExitStack() as stack:
                    for obj, attr, kwargs in (
                        (main.config, "AUTH_ENABLED", {"new": False}),
                        (main.tmux_mgr, "session_exists", {"return_value": True}),
                        (main.pty, "fork", {"return_value": (99999999, read_fd)}),
                        (main, "_set_winsize", {}), (main, "_client_scheme", {"return_value": "ws"}),
                        (main.presence_store, "add_ws", {}), (main.presence_store, "drop_ws", {}),
                        (main.terminal_restart, "is_mutating", {"return_value": False}),
                        (main.os, "kill", {}), (main.os, "waitpid", {}),
                    ):
                        stack.enter_context(patch.object(obj, attr, **kwargs))
                    try:
                        await asyncio.wait_for(main.ws_term(Socket(), "flow_overload"), 3)
                    finally:
                        os.close(write_fd)
                self.assertIn(1013, codes)

    async def _transport_case(self, enabled):
        read_fd, write_fd = os.pipe()
        os.set_blocking(write_fd, False)
        payload = ("中文终端完整输出\r\n" * 50000).encode()
        incoming = asyncio.Queue()
        browser = asyncio.Queue()
        first_window = asyncio.Event()
        input_release = asyncio.Event()
        input_completed = asyncio.Event()
        parsed = bytearray()
        parsed_count = 0
        sent_count = 0
        peak = 0
        input_value = "输入不能被输出阻塞"

        class Socket:
            query_params = {"flow": "1"} if enabled else {}
            cookies = {}
            headers = {}
            client = None
            async def accept(self): pass
            async def send_bytes(self, data):
                nonlocal sent_count, peak
                sent_count += len(data)
                peak = max(peak, sent_count - parsed_count)
                browser.put_nowait(data)
                if sent_count >= WINDOW_BYTES:
                    first_window.set()
                if sent_count > WINDOW_BYTES:
                    input_release.set()
            async def close(self, **kwargs):
                incoming.put_nowait(None)
                browser.put_nowait(None)
            async def receive_text(self):
                value = await incoming.get()
                if value is None:
                    raise WebSocketDisconnect()
                return json.dumps(value)

        async def producer():
            offset = 0
            try:
                while offset < len(payload):
                    try:
                        offset += os.write(write_fd, payload[offset:offset + 65536])
                    except BlockingIOError:
                        await asyncio.sleep(.001)
            finally:
                os.close(write_fd)

        async def consumer():
            nonlocal parsed_count
            await first_window.wait()
            await asyncio.sleep(.02)
            if enabled:
                self.assertEqual(sent_count, WINDOW_BYTES)
            await incoming.put({"type": "input", "data": input_value})
            for _ in range(100):
                if write_input.await_count:
                    break
                await asyncio.sleep(.001)
            write_input.assert_awaited_once_with(read_fd, input_value.encode())
            while True:
                chunk = await browser.get()
                if chunk is None:
                    break
                await asyncio.sleep(.001)
                parsed.extend(chunk)
                parsed_count += len(chunk)
                if enabled:
                    await incoming.put({"type": "ack", "bytes": len(chunk)})

        with ExitStack() as stack:
            for obj, attr, kwargs in (
                (main.config, "AUTH_ENABLED", {"new": False}),
                (main.tmux_mgr, "session_exists", {"return_value": True}),
                (main.pty, "fork", {"return_value": (99999999, read_fd)}),
                (main, "_set_winsize", {}),
                (main, "_client_scheme", {"return_value": "ws"}),
                (main.presence_store, "add_ws", {}),
                (main.presence_store, "drop_ws", {}),
                (main.terminal_restart, "is_mutating", {"return_value": False}),
                (main.os, "waitpid", {}),
            ):
                stack.enter_context(patch.object(obj, attr, **kwargs))
            kill = stack.enter_context(patch.object(main.os, "kill"))
            async def blocked_input(fd, data):
                if enabled:
                    await input_release.wait()
                input_completed.set()
            write_input = stack.enter_context(patch.object(main, "_write_pty_input", new_callable=AsyncMock,
                                                          side_effect=blocked_input))
            tasks = [asyncio.create_task(main.ws_term(Socket(), "flow_test")),
                     asyncio.create_task(producer()), asyncio.create_task(consumer())]
            try:
                await asyncio.wait_for(asyncio.gather(*tasks), 10)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            kill.assert_called_once_with(99999999, main.signal.SIGKILL)
        self.assertEqual(hashlib.sha256(parsed).digest(), hashlib.sha256(payload).digest())
        if enabled:
            self.assertLessEqual(peak, WINDOW_BYTES)
        self.assertTrue(input_completed.is_set())


if __name__ == "__main__":
    unittest.main()
