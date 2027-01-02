"""Per-process admission control. Run python -m siteimage_pause <socket> status|pause|resume."""
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import tempfile


class SiteImagePause:
    def __init__(self):
        self.open = asyncio.Event()
        self.open.set()
        self.claiming = Counter()
        self.active = Counter()

    async def receive(self, source, read, *args, wait=True, **kwargs):
        while not self.open.is_set():
            if not wait:
                return None
            await self.open.wait()
        self.claiming[source] += 1
        try:
            job = await read(*args, **kwargs)
            if job:
                self.active[source] += 1
            return job
        finally:
            self.claiming[source] -= 1

    def finished(self, source):
        self.active[source] -= 1

    def command(self, command):
        if command == "pause":
            self.open.clear()
        elif command == "resume":
            self.open.set()
        elif command != "status":
            raise ValueError("Unknown command")
        paused = not self.open.is_set()
        return dict(pid=os.getpid(), paused=paused, claiming=dict(self.claiming),
                    active=dict(self.active), drained=paused and not any(self.claiming.values())
                    and not any(self.active.values()))

    async def serve(self, label='siteimage'):
        async def handle(reader, writer):
            try:
                command = (await asyncio.wait_for(reader.readline(), 3)).decode().strip()
                writer.write(json.dumps(self.command(command)).encode() + b"\n")
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        with tempfile.TemporaryDirectory(prefix=f"{label}-control-") as directory:
            path = Path(directory) / "control.sock"
            async with await asyncio.start_unix_server(handle, path=str(path)) as server:
                print(f"[{label}] control={path} pid={os.getpid()}", flush=True)
                await server.serve_forever()


async def request(path, command):
    reader, writer = await asyncio.open_unix_connection(path)
    try:
        writer.write(command.encode() + b"\n")
        await writer.drain()
        print((await asyncio.wait_for(reader.readline(), 5)).decode().strip())
    finally:
        writer.close()
        await writer.wait_closed()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("socket")
    parser.add_argument("command", choices=["pause", "resume", "status"])
    args = parser.parse_args()
    asyncio.run(request(args.socket, args.command))
