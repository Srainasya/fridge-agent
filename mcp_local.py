"""Start or check this project's loopback-only public recipe MCP service.

Use the same Python environment as the project, for example:
    python mcp_local.py start
    python mcp_local.py check

The check initializes an MCP session and lists its tools. It never calls a
recipe provider, opens the inventory database, or changes the model settings.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parent
EXPECTED_NAME = "Public Recipe Search"
EXPECTED_TOOLS = {"find_public_recipes", "public_recipe_details"}


def _dependencies() -> Path | None:
    """Support this machine's staged packages as well as a normal project venv."""
    staged = Path(tempfile.gettempdir()) / "pantry-project-deps"
    if staged.is_dir() and str(staged) not in sys.path:
        sys.path.append(str(staged))
    return staged if staged.is_dir() else None


async def _probe(port: int) -> dict:
    _dependencies()
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    url = f"http://127.0.0.1:{port}/mcp"
    # Only the fixed loopback endpoint is used. Do not route a local health
    # check through an inherited HTTP proxy or follow a different origin.
    async with httpx.AsyncClient(timeout=3, trust_env=False) as http_client:
        async with streamable_http_client(url, http_client=http_client) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                initialized = await session.initialize()
                listed = await session.list_tools()
                names = {item.name for item in listed.tools}
                if initialized.serverInfo.name != EXPECTED_NAME or not EXPECTED_TOOLS <= names:
                    raise RuntimeError("This port belongs to a different MCP service; nothing was changed.")
                return {"ready": True, "url": url, "server": initialized.serverInfo.name,
                        "tools": sorted(names)}


def check(port: int) -> dict:
    try:
        return asyncio.run(asyncio.wait_for(_probe(port), timeout=5))
    except TimeoutError as error:
        raise RuntimeError(f"本機食譜 MCP 連接埠 {port} 的工具握手在 5 秒內未完成。") from error


def _listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(0.3)
        return connection.connect_ex(("127.0.0.1", port)) == 0


def start(port: int, timeout: float) -> dict:
    if _listening(port):
        return {**check(port), "started": False, "pid": None}

    staged = _dependencies()
    child_env = os.environ.copy()
    if staged:
        current_paths = child_env.get("PYTHONPATH", "").split(os.pathsep)
        if str(staged) not in current_paths:
            child_env["PYTHONPATH"] = os.pathsep.join([*filter(None, current_paths), str(staged)])
    child_env["PANTRY_MCP_PORT"] = str(port)
    child_env["PYTHONIOENCODING"] = "utf-8"
    log_path = Path(tempfile.gettempdir()) / f"fridge-recipe-mcp-{port}.log"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with log_path.open("a", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "mcp_recipes.py")], cwd=ROOT,
            env=child_env, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, creationflags=flags,
        )

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Recipe MCP did not start; see {log_path}")
        if _listening(port):
            try:
                return {**check(port), "started": True, "pid": process.pid, "log": str(log_path)}
            except Exception:
                # Opening a TCP listener can precede MCP/session readiness.
                # Retry only a process started here; an existing foreign
                # service was checked once above and is never replaced.
                pass
        time.sleep(0.2)
    raise RuntimeError(f"Recipe MCP is not ready yet (PID {process.pid}); see {log_path}. No process was stopped.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Start/check the project's local recipe MCP without touching inventory.")
    parser.add_argument("action", choices=("start", "check"), nargs="?", default="check")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--timeout", type=float, default=12)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or not 1 <= args.timeout <= 30:
        parser.error("Use a port from 1024 to 65535 and a startup timeout from 1 to 30 seconds.")
    try:
        result = start(args.port, args.timeout) if args.action == "start" else check(args.port)
    except Exception as error:
        print(json.dumps({"ready": False, "error": str(error)}, ensure_ascii=False))
        return 1
    result["PANTRY_RECIPE_MCP_URL"] = result["url"]
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
