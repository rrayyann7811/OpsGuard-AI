"""Process-local admission and serialized, off-event-loop persistence."""
import asyncio
import logging
from collections import deque
from time import perf_counter

from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout

logger = logging.getLogger(__name__)


class IngestQueue:
    def __init__(self, settings, write):
        self.queue = asyncio.Queue(maxsize=settings.ingest_queue_size)
        self.settings = settings
        self.write = write
        self.accepted = self.dropped = self.written = self.duplicates = 0
        self.last_batch_ms = 0.0
        self.closing = False
        self.task = asyncio.create_task(self.run(), name="incident-writer")

    def metrics(self):
        return {"queue_depth": self.queue.qsize(), "accepted": self.accepted,
                "dropped": self.dropped, "written": self.written, "duplicates": self.duplicates,
                "last_batch_ms": self.last_batch_ms}

    def submit(self, event, wait=False):
        if self.closing or self.queue.full():
            self.dropped += 1
            raise asyncio.QueueFull
        reply = asyncio.get_running_loop().create_future() if wait else None
        self.queue.put_nowait((event, reply, perf_counter()))
        self.accepted += 1
        return reply

    def finish(self, item, result):
        _, reply, _ = item
        if result is None:
            self.dropped += 1
        elif result["duplicate"]:
            self.duplicates += 1
        else:
            self.written += 1
        if reply is not None and not reply.done():
            reply.set_result(result)
        self.queue.task_done()

    async def run(self):
        while True:
            first = await self.queue.get()
            if first is None:
                self.queue.task_done()
                return
            batch = deque([first])
            try:
                deadline = batch[0][2] + self.settings.ingest_batch_max_wait_ms / 1000
                while len(batch) < self.settings.ingest_batch_size:
                    if not self.queue.empty():
                        batch.append(self.queue.get_nowait())
                    elif self.closing or perf_counter() >= deadline:
                        break
                    else:
                        try:
                            async with asyncio.timeout(deadline - perf_counter()):
                                item = await self.queue.get()
                                if item is None:
                                    self.queue.task_done()
                                    break
                                batch.append(item)
                        except TimeoutError:
                            break
                started = perf_counter()
                await self.process(batch)
                self.last_batch_ms = round((perf_counter() - started) * 1000, 3)
            except asyncio.CancelledError:
                logger.error("Shutdown timed out with %d unconfirmed events in flight", len(batch))
                for item in batch:
                    self.finish(item, None)
                raise

    async def persist(self, events):
        delay = .1
        while True:
            try:
                return await asyncio.to_thread(self.write, events)
            except (OperationalError, PoolTimeout):
                logger.warning("Database unavailable, retrying %d queued events", len(events))
                await asyncio.sleep(delay)
                delay = min(2, delay * 2)

    async def process(self, batch):
        try:
            results = await self.persist([item[0] for item in batch])
        except Exception:
            # Isolate failures in fresh transactions, preserving arrival order.
            # Only outstanding items remain in the deque if shutdown interrupts.
            while batch:
                event = batch[0][0]
                try:
                    result, = await self.persist([event])
                except Exception:
                    logger.error("Dropping event_id=%s", event[0].event_id)
                    result = None
                self.finish(batch.popleft(), result)
        else:
            for item, result in zip(batch, results, strict=True):
                self.finish(item, result)

    async def close(self):
        self.closing = True
        if self.queue.empty():
            # Wake a writer waiting for its first item or a long coalescing window.
            self.queue.put_nowait(None)
        try:
            await asyncio.wait_for(self.queue.join(), self.settings.ingest_shutdown_timeout_seconds)
        except TimeoutError:
            logger.error("Shutdown dropping %d queued events", self.queue.qsize())
        finally:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            while not self.queue.empty():
                item = self.queue.get_nowait()
                if item is None:
                    self.queue.task_done()
                else:
                    self.finish(item, None)
