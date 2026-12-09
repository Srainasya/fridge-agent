"""Start the web app and its recipe MCP using the selected model configuration."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description="啟動冰箱開飯與食譜 MCP")
    parser.add_argument("--port", type=int, default=8763)
    parser.add_argument("--mcp-port", type=int, default=8765)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--demo", action="store_true", help="使用隔離的示範庫存")
    args = parser.parse_args()
    if not all(1024 <= port <= 65535 for port in (args.port, args.mcp_port)) or args.port == args.mcp_port:
        parser.error("網頁與 MCP 需使用不同的 1024–65535 連接埠。")

    # Also support this computer's staged dependencies; normal installations
    # continue to use their virtual environment's packages.
    from mcp_local import _dependencies, start
    staged = _dependencies()
    if staged:
        paths = [item for item in os.getenv("PYTHONPATH", "").split(os.pathsep) if item]
        if str(staged) not in paths:
            os.environ["PYTHONPATH"] = os.pathsep.join([*paths, str(staged)])
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        parser.error("請先在 Python 3.12 環境安裝 requirements-maf.txt 與 requirements-web.txt。")

    os.environ.setdefault("PANTRY_LLM", "demo")
    os.environ["PANTRY_DEMO"] = "1" if args.demo else "0"
    os.environ["PANTRY_FILE_MCP"] = "1"
    os.environ["PANTRY_RECIPE_MCP_URL"] = f"http://127.0.0.1:{args.mcp_port}/mcp"
    os.environ["PANTRY_MCP_PORT"] = str(args.mcp_port)
    database = Path(os.getenv("PANTRY_DB") or "instance/kitchen.sqlite3")
    os.environ["PANTRY_DB"] = str((database if database.is_absolute() else ROOT / database).resolve())
    os.chdir(ROOT)
    try:
        ready = start(args.mcp_port, timeout=12).get("ready")
    except Exception:
        ready = False
    if not ready:
        # The recipe adapters use their direct provider when the local service is unavailable.
        os.environ.pop("PANTRY_RECIPE_MCP_URL", None)
        print("本機食譜 MCP 暫時無法啟動，網頁會使用可用的查詢來源。", file=sys.stderr)

    import web_demo
    sys.argv = ["web_demo.py", "--maf", "--port", str(args.port)]
    if args.browser:
        sys.argv.append("--browser")
    if args.demo:
        sys.argv.append("--demo")
    web_demo.main()


if __name__ == "__main__":
    main()
