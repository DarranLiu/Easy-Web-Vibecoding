"""Per-WebSocket terminal output flow control and display recovery."""
import asyncio
import re

WINDOW_BYTES = 256 * 1024

# tmux may transmit a wide, reverse-video paste cell at a line wrap, then
# immediately erase both halves (BS, EL1, CUF). Its backing grid is intact.
_ERASED_WIDE = re.compile(rb"\x1b\[7m[\xe3-\xef][\x80-\xbf]{2}\x1b\(B\x1b\[m\x08\x1b\[1K\x1b\[C")
_OVERLAP = 20  # One byte less than the fixed 21-byte signature.


class WideCellRefresh:
    def __init__(self, redraw):
        self.redraw = redraw
        self._tail = b""
        self._pending = False
        self._task = None
        self._next = 0.0

    def observe(self, data):
        # Look across PTY packet boundaries without copying the output stream.
        boundary = self._tail + data[:_OVERLAP]
        self._tail = data[-_OVERLAP:] if len(data) >= _OVERLAP else boundary[-_OVERLAP:]
        if not (_ERASED_WIDE.search(boundary) or _ERASED_WIDE.search(data)):
            return
        self._pending = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._refresh())

    async def _refresh(self):
        loop = asyncio.get_running_loop()
        while self._pending:
            await asyncio.sleep(max(0.035, self._next - loop.time()))
            self._pending = False
            self._next = loop.time() + 0.12
            await asyncio.to_thread(self.redraw)

    async def close(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


class OutputWindow:
    def __init__(self, limit=WINDOW_BYTES):
        self.limit = limit
        self.outstanding = 0
        self._changed = asyncio.Event()

    async def reserve(self, size):
        if not 0 < size <= self.limit:
            raise ValueError("Invalid terminal output chunk")
        while self.outstanding + size > self.limit:
            self._changed.clear()
            await self._changed.wait()
        self.outstanding += size

    def acknowledge(self, size):
        # bool is an int in Python; reject it, floats, negatives and excess credit.
        if type(size) is not int or not 0 < size <= self.outstanding:
            raise ValueError("Invalid terminal output acknowledgement")
        self.outstanding -= size
        self._changed.set()
