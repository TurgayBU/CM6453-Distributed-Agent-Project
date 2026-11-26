"""
Worker ajanları (frontend, backend, database, testing, integration, review) tek bilgisayarda başlatır (demo / sunum için, S2-08).

Adresler ve ajan adları shared/config.py'deki AGENT_ENDPOINTS'ten, kategoriler
ve modeller veritabanından (yoksa varsayılan eşlemeden) okunur.

    python worker-agents/run_local_agents.py
    (Ctrl+C ile kapatılır)

Ekipte her ajan kendi bilgisayarında çalışacaksa bunun yerine her kişi
kendi ajanını başlatır:
    python worker-agents/common/agent_server.py --name agent_melisa --category frontend --port 8101
"""
import sqlite3
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

from shared import config  # noqa: E402
from agent_server import WorkerAgent, make_server  # noqa: E402

DEFAULT_CATEGORIES = {
    "agent_melisa": "frontend",
    "agent_merve": "backend",
    "agent_esra": "database",
    "agent_okan": "testing",
    "agent_ilayda": "integration",
    "agent_melisa_review": "review",
}


def agent_info_from_db(db_path: Path) -> dict:
    if not Path(db_path).exists():
        return {}
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT agent_name, category, model_name FROM agents").fetchall()
    return {name: (category, model) for name, category, model in rows}


def main() -> None:
    info = agent_info_from_db(config.DB_PATH)
    servers = []
    for name, url in config.AGENT_ENDPOINTS.items():
        category, model = info.get(name, (DEFAULT_CATEGORIES.get(name), None))
        if category not in DEFAULT_CATEGORIES.values():
            print(f"Atlandı: {name} (worker kategorisi yok: {category})")
            continue
        port = urlparse(url).port
        server = make_server(WorkerAgent(name, category, model_name=model), "0.0.0.0", port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        print(f"{name:<14} {category:<9} -> {url}")
    print("Ajanlar çalışıyor. Kapatmak için Ctrl+C.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nKapatılıyor...")
        for s in servers:
            s.shutdown()
            s.server_close()


if __name__ == "__main__":
    main()
