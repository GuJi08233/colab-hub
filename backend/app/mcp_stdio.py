"""Stdio entrypoint for running Colab Hub MCP Server locally."""

from __future__ import annotations

import asyncio

from app.database import create_all_tables, dispose_engine, init_engine
from app.mcp_server import mcp_server


async def _run() -> None:
    init_engine()
    await create_all_tables()
    try:
        await mcp_server.run_stdio_async()
    finally:
        await dispose_engine()


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
