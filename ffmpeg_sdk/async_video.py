"""Bounded, ordered asyncio access to a single-owner video session."""

from __future__ import annotations

import asyncio
from threading import Event, Semaphore, Thread

from .video import Frame, VideoReader


class AsyncVideoReader:
    """Read a local file in presentation order from one async consumer.

    Use `async with` to open the session and `async for` or `await reader.read()`
    to consume it. At most `prefetch` reads can be pending or buffered in total.
    The caller owns each delivered Frame, even after the reader closes.
    """

    def __init__(self, path, *, prefetch: int = 2, color=None, device: str = "cpu"):
        if isinstance(prefetch, bool) or not isinstance(prefetch, int) or prefetch < 1:
            raise ValueError("prefetch must be a positive integer")
        if not isinstance(device, str):
            raise TypeError("Pass a device name so the decoder thread can open its own device")
        self._path = path
        self._color = color
        self._device = device
        self._slots = Semaphore(prefetch)
        self._stop = Event()
        self._queue: asyncio.Queue[Frame | BaseException | None] = asyncio.Queue()
        self._thread: Thread | None = None
        self._closing: asyncio.Task[None] | None = None
        self._open = self._reading = self._eof = False
        self.position = 0

    def _decode(self, loop: asyncio.AbstractEventLoop) -> None:
        def send(item):
            loop.call_soon_threadsafe(self._queue.put_nowait, item)

        try:
            with VideoReader(self._path, color=self._color, device=self._device) as reader:
                self.width, self.height, self.fps = reader.width, reader.height, reader.fps
                self.color, self.signal = reader.color, reader.signal
                self.codec, self.pixel_format = reader.codec, reader.pixel_format
                self.device = reader.device
                send(None)  # Open succeeded. Subsequent messages are frames and EOF.
                while True:
                    # Reserve capacity before decoding, including frames whose
                    # delivery callback is still waiting on the event loop.
                    self._slots.acquire()
                    if self._stop.is_set():
                        return
                    frame = reader.read()
                    if frame is None:
                        break
                    send(frame)
                    del frame
        except BaseException as error:  # noqa: BLE001 - re-raised on the event loop
            send(error)
        else:
            send(None)

    async def _receive(self) -> Frame | None:
        try:
            item = await self._queue.get()
            if self._stop.is_set():
                raise ValueError("Reader closed")
            if isinstance(item, BaseException):
                raise item
            return item
        except BaseException:
            await self.aclose()
            raise

    async def __aenter__(self):
        if self._thread is not None or self._stop.is_set():
            raise ValueError("Reader already opened or closed")
        self._thread = Thread(
            target=self._decode, args=(asyncio.get_running_loop(),), name="intercut-video"
        )
        self._thread.start()
        await self._receive()
        self._open = True
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    def __aiter__(self) -> AsyncVideoReader:
        return self

    async def __anext__(self) -> Frame:
        frame = await self.read()
        if frame is None:
            raise StopAsyncIteration
        return frame

    async def read(self) -> Frame | None:
        """Wait for the next frame or return None at EOF."""
        if self._eof:
            return None
        if not self._open:
            raise ValueError("Use an open AsyncVideoReader inside async with")
        if self._reading:
            raise RuntimeError("Concurrent reads are unsupported")
        self._reading = True
        try:
            frame = await self._receive()
            if frame is None:
                self._eof = True
                await self.aclose()
            else:
                self.position += 1
                self._slots.release()
            return frame
        finally:
            self._reading = False

    async def _join(self) -> None:
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join)
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)  # Wake a read interrupted by an explicit aclose().

    async def aclose(self) -> None:
        """Discard buffered frames and wait for the owner to close the decoder."""
        if self._closing is None:
            self._open = False
            self._stop.set()
            self._slots.release()  # The owner may be waiting on a full buffer.
            self._closing = asyncio.create_task(self._join())

        # Cancellation can't interrupt a native read. Finish joining even if
        # the consumer is cancelled during context exit.
        cancelled = None
        while not self._closing.done():
            try:
                await asyncio.shield(self._closing)
            except asyncio.CancelledError as error:
                cancelled = error
        self._closing.result()
        if cancelled is not None:
            raise cancelled
