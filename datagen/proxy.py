import asyncio
from datetime import datetime, timezone
from random import Random

HOST = "127.0.0.1"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Proxy:
    def __init__(self, upstream, seed):
        self.upstream = upstream
        self.random = Random(seed)
        self.clients = set()
        self.set_fault()

    def set_fault(self, latency=0, drops=0, partition=False):
        self.latency, self.drops, self.partition = latency, drops, partition
        for writer in self.clients:
            writer.close()  # retire keep-alive connections at each transition
        return now()

    async def connect(self, reader, writer):
        self.clients.add(writer)
        peer = None
        tasks = []
        try:
            if self.partition or self.random.random() < self.drops:
                return
            incoming, peer = await asyncio.open_connection(HOST, self.upstream)
            tasks = [
                asyncio.create_task(self.pipe(reader, peer, self.latency)),
                asyncio.create_task(self.pipe(incoming, writer, 0)),
            ]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.clients.remove(writer)
            writer.close()
            if peer:
                peer.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def pipe(reader, writer, latency):
        while data := await reader.read(65536):
            if latency:
                await asyncio.sleep(latency)
            writer.write(data)
            await writer.drain()
