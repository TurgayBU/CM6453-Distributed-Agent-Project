"""Testlerde gerçek worker ajan sunucusu (boş portta) başlatmak için yardımcılar."""
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

from agent_server import WorkerAgent, make_server  # noqa: E402


@contextmanager
def running_agent(name, category, **kwargs):
    """Ajanı 127.0.0.1'de rastgele bir portta başlatır; (agent, url) verir."""
    agent = WorkerAgent(name, category, **kwargs)
    server = make_server(agent, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield agent, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
