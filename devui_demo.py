"""Inspect the actual dinner workflow in Agent Framework DevUI."""
import argparse
from contextlib import contextmanager
import logging
import socket
from threading import Thread

from dotenv import load_dotenv

from kitchen import ROOT, Kitchen, KitchenError
from maf_app import build_plan_workflow, dinner_agent, provider, receipt_agent

logger = logging.getLogger(__name__)


def devui_entities(kitchen: Kitchen) -> list:
    entities = [build_plan_workflow(kitchen)]
    try:
        client = provider()
        if client is not None:
            entities.append(dinner_agent(kitchen, client=client))
            entities.append(receipt_agent())
    except KitchenError:
        logger.warning("DevUI uses the entities available with the current model configuration.")
    return entities


@contextmanager
def local_devui(kitchen: Kitchen, port: int = 8080):
    """Serve the project's read-only tools on a separate loopback origin."""
    from agent_framework.observability import enable_instrumentation
    from agent_framework_devui import DevServer
    import uvicorn

    host = "127.0.0.1"
    with socket.socket() as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((host, port))
        except OSError:
            # A separate DevUI instance or another app may already use 8080.
            listener.bind((host, 0))
        port = listener.getsockname()[1]
        listener.listen()
        enable_instrumentation(enable_sensitive_data=False)
        devui = DevServer(host=host, port=port, auth_enabled=False)
        devui.set_pending_entities(devui_entities(kitchen))
        server = uvicorn.Server(uvicorn.Config(devui.get_app(), host=host, port=port, log_level="warning",
                                               access_log=False, timeout_graceful_shutdown=3))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True, name="pantry-devui")
        worker.start()
        try:
            yield f"http://{host}:{port}/"
        finally:
            server.should_exit = True
            worker.join(timeout=5)


if __name__ == "__main__":
    from agent_framework_devui import serve

    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="啟動冰箱開飯 DevUI")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    kitchen = Kitchen()
    kitchen.setup(seed=True)
    serve(entities=devui_entities(kitchen), host="127.0.0.1", port=args.port,
          auto_open=False, instrumentation_enabled=True, auth_enabled=False)
