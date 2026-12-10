"""CLI entrypoint for launching Colab Hub server."""

from __future__ import annotations

import argparse
import os

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Colab Hub VPS control panel server")
    parser.add_argument("--host", default=os.getenv("COLAB_HUB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("COLAB_HUB_PORT", "8000")))
    parser.add_argument("--demo", action="store_true", help="Enable demo/mock Colab backend")
    parser.add_argument("--reload", action="store_true", help="Enable uvicorn auto-reload")
    args = parser.parse_args()

    if args.demo:
        os.environ["COLAB_HUB_DEMO_MODE"] = "true"

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
