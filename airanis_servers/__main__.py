"""All the servers in one process, each on its own port: `python -m airanis_servers` (AIRANIS_SERVERS chooses them,
comma-separated; default all but code and create, which need a sandbox and your models). One of them alone: `python -m airanis_servers.<name>`."""
from __future__ import annotations

import asyncio
import importlib
import logging
import os

import uvicorn

SERVERS = {"geo": "Geo", "weather": "Weather", "web": "Web", "encyclopedia": "Encyclopedia", "map": "Map",
           "images": "Images", "chart": "Chart", "office": "Office", "news": "News", "reading": "Reading",
           "shopping": "Shopping", "music": "Music", "code": "Code", "create": "Create"}


async def main() -> None:
    wanted = [s.strip() for s in os.environ.get("AIRANIS_SERVERS", ",".join(s for s in SERVERS if s not in ("code", "create"))).split(",") if s.strip()]
    unknown = set(wanted) - set(SERVERS)
    if unknown:
        raise SystemExit(f"unknown servers: {sorted(unknown)} (known: {sorted(SERVERS)})")
    runs = []
    for name in wanted:
        service = getattr(importlib.import_module(f"airanis_servers.{name}"), SERVERS[name])()
        if not service.token and service.host not in ("127.0.0.1", "localhost", "::1"):
            logging.warning("%s listens on %s without a token", name, service.host)
        logging.warning("%s on %s:%s", name, service.host, service.port)
        runs.append(uvicorn.Server(uvicorn.Config(service.asgi(), host=service.host, port=service.port, log_level="warning")).serve())
    await asyncio.gather(*runs)


if __name__ == "__main__":
    asyncio.run(main())
