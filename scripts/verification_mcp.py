"""Изолированный SSE-сервер для проверок с собственным хранилищем снимков."""
import asyncio
import os
import socket
import sys
from contextlib import asynccontextmanager

import httpx


@asynccontextmanager
async def verification_mcp(data_dir):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "proteome.bio_server", "--port", str(port),
        env={**os.environ, "DATA_DIR": str(data_dir.resolve())},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    address = f"http://127.0.0.1:{port}"
    previous_url = os.environ.get("PROTEOME_SSE_URL")
    try:
        async with asyncio.timeout(10), httpx.AsyncClient(trust_env=False) as client:
            while process.returncode is None:
                try:
                    response = await client.get(address + "/health", timeout=1)
                    if response.is_success:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(.1)
            else:
                raise RuntimeError("Проверочный SSE-сервер завершился при запуске")

        os.environ["PROTEOME_SSE_URL"] = address + "/sse"
        yield
    finally:
        if previous_url is None:
            os.environ.pop("PROTEOME_SSE_URL", None)
        else:
            os.environ["PROTEOME_SSE_URL"] = previous_url
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except TimeoutError:
                process.kill()
                await process.wait()
