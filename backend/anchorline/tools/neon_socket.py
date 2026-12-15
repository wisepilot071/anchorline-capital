"""Carry PostgreSQL through a private Unix socket and a verified Neon TLS WebSocket."""
import asyncio
from pathlib import Path
import os
from dotenv import dotenv_values
from sqlalchemy.engine import make_url
from websockets.asyncio.client import connect


async def main():
    host = make_url(dotenv_values(".env")["NEON_DATABASE_URL"]).host.replace("-pooler.", ".")
    if not host.endswith(".neon.tech"):
        raise ValueError("Expected a Neon host")

    async def forward(reader, writer):
        try:
            async with connect("wss://" + host + "/v2", compression=None, close_timeout=2, max_size=None) as ws:
                async def upload():
                    while chunk := await reader.read(65536):
                        await ws.send(chunk)

                async def download():
                    async for chunk in ws:
                        writer.write(chunk)
                        await writer.drain()

                tasks = [asyncio.create_task(fn()) for fn in (upload, download)]
                _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except Exception as exc:
            print(type(exc).__name__, flush=True)
        finally:
            writer.close()

    os.umask(0o077)
    runtime = Path.cwd() / ".neon-runtime"
    runtime.mkdir(exist_ok=True, mode=0o700)
    async with await asyncio.start_unix_server(forward, str(runtime / ".s.PGSQL.5432")) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
