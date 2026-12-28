"""Local, read-only count of unfinished handlers for destructive-pop queues."""

import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import tempfile


TASK_PREFIX = "legacy-job:"


@asynccontextmanager
async def memory_status(worker):
    async def respond(reader, writer):
        try:
            counts = Counter(
                task.get_name().removeprefix(TASK_PREFIX)
                for task in asyncio.all_tasks()
                if task.get_name().startswith(TASK_PREFIX)
            )
            result = {"worker": worker, "pid": os.getpid(),
                      "legacy_inflight": sum(counts.values()), "by_queue": dict(counts)}
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    # Only the service account can traverse the temporary directory.
    with tempfile.TemporaryDirectory(prefix=f"nabex-{worker}-{os.getpid()}-") as directory:
        path = Path(directory) / "status.sock"
        async with await asyncio.start_unix_server(respond, path=path):
            print(f"[{worker}] memory_status_socket={path}", flush=True)
            yield path


async def read_status(path):
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            return json.loads(await reader.readline())
        finally:
            writer.close()
            await writer.wait_closed()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket", help="memory_status_socket from this instance's startup log")
    print(json.dumps(asyncio.run(read_status(parser.parse_args().socket))))
