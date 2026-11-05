"""
Master Agent - Main entry point

Uçtan uca akış: gereksinim al -> alt görevlere böl -> ajan seç -> gönder.

Kullanım:
    python main.py --mock "gereksinim metni"
        Ollama ve ajanlar olmadan: sahte LLM + sahte gönderim (demo/test).

    python main.py "gereksinim metni"
        Gerçek LLM (Ollama, config.MASTER_MODEL) ile görev bölme + sahte gönderim.

    python main.py --dispatch http "gereksinim metni"
        S2-05 gerçek dağıtım: ajan durumları /heartbeat ile yenilenir, adaylar
        DB'den (config.DB_PATH) okunur, görevler config.AGENT_ENDPOINTS'teki
        worker ajanlara HTTP ile gönderilir, sonuç DB'ye yazılır.
        Önce: init_db.py -> seed_agents.py -> import_model_scores.py ve
        worker-agents/run_local_agents.py (veya her ajan kendi agent_server.py'si).
"""
import argparse
import json
import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

# shared/ klasörünü import edebilmek için repo kökünü yola ekle
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import master_agent  # noqa: E402  (MasterAgent'ı bilerek modül üzerinden kullanıyoruz)
from shared import config as shared_config  # noqa: E402

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_INVALID_REQUIREMENT = 2
EXIT_RUNTIME_ERROR = 1

MOCK_TASKS = {"tasks": [
    {"category": "frontend", "title": "Arayüz", "description": "Kullanıcı ekranları", "priority": 1,
     "weights": {"coding": 0.7, "reasoning": 0.2, "context": 0.1}},
    {"category": "backend", "title": "API", "description": "İş mantığı ve servisler", "priority": 2,
     "weights": {"coding": 0.4, "reasoning": 0.5, "context": 0.1}},
    {"category": "database", "title": "Şema", "description": "Tablolar ve sorgular", "priority": 3,
     "weights": {"coding": 0.2, "reasoning": 0.6, "context": 0.2}},
    {"category": "testing", "title": "Testler", "description": "Birim ve entegrasyon testleri", "priority": 4,
     "weights": {"coding": 0.3, "reasoning": 0.5, "context": 0.2}},
]}


class MockLLM:
    """Ollama gerektirmeyen sahte LLM istemcisi: her zaman geçerli 4 görev döndürür."""

    def generate(self, prompt: str) -> str:
        return json.dumps(MOCK_TASKS, ensure_ascii=False)


class InMemoryDB:
    """`DatabaseInterface` için bellek içi sahte DB."""

    def __init__(self) -> None:
        self.requirements: list[dict] = []

    def save_requirement(self, text: str) -> str:
        req_id = str(len(self.requirements) + 1)
        self.requirements.append(
            {"id": req_id, "text": text, "created_at": datetime.now().isoformat(timespec="seconds")}
        )
        return req_id


def build_agent(use_mock: bool) -> master_agent.MasterAgent:
    """Config'i kullanarak MasterAgent'ı oluşturur."""
    if use_mock:
        llm = MockLLM()
    else:
        from llm_client import OllamaClient

        llm = OllamaClient(
            model=shared_config.MASTER_MODEL,
            base_url=shared_config.OLLAMA_HOST,
            timeout=shared_config.OLLAMA_TIMEOUT,
            think=getattr(shared_config, "OLLAMA_THINK", None),
        )
    return master_agent.MasterAgent(llm_client=llm, db=InMemoryDB(), config=shared_config)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Master Agent: gereksinimi al, böl ve dağıt.")
    parser.add_argument("requirement", help="Gereksinim metni")
    parser.add_argument("--mock", action="store_true",
                        help="Sahte LLM kullan (Ollama gerekmez)")
    parser.add_argument("--dispatch", choices=("mock", "http"), default="mock",
                        help="mock: sahte gönderim; http: gerçek ajanlara gönder ve DB'ye yaz (S2-05)")
    parser.add_argument("--db", default=str(shared_config.DB_PATH),
                        help="--dispatch http için SQLite veritabanı yolu")
    parser.add_argument("-v", "--verbose", action="store_true", help="Logları göster (INFO)")
    return parser.parse_args(argv)


def print_routes(routes: list) -> None:
    print(f"{'Kategori':<10} {'Ajan':<14} {'Durum':<7} Başlık / Hata")
    for r in routes:
        task = r["task"]
        if r["send_status"] == "sent":
            extra = r["payload"].get("title", "")
        elif r["send_status"] == "pending":  # S3-07: bağımlılığını bekliyor
            extra = "bekliyor: " + ", ".join(r.get("waiting_for") or [])
        else:
            extra = r["error"] or ""
        print(f"{task.task_type:<10} {str(r['target_agent']):<14} {r['send_status']:<7} {extra}")


def _distribute_http(agent: master_agent.MasterAgent, requirement: str, tasks: list, db_path: str) -> list:
    from agent_client import HttpAgentClient
    from distribution import distribute

    path = Path(db_path)
    if not path.exists():
        raise RuntimeError(
            f"Veritabanı bulunamadı: {path}. Önce init_db.py, seed_agents.py ve "
            "import_model_scores.py çalıştırın."
        )
    client = HttpAgentClient(shared_config.AGENT_ENDPOINTS, timeout=shared_config.DISPATCH_TIMEOUT)
    agent.state = "dispatching"
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        result = distribute(conn, requirement, tasks, send=client,
                            endpoints=shared_config.AGENT_ENDPOINTS, config=shared_config)
    agent.state = "done"
    print(f"DB requirement id: {result['requirement_id']}  "
          f"(gönderilen: {result['sent']}, başarısız: {result['failed']})")
    return result["routes"]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    agent = build_agent(args.mock)

    try:
        req_id = agent.receive_requirement(args.requirement)
    except master_agent.InvalidRequirementError as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return EXIT_INVALID_REQUIREMENT
    except Exception as exc:
        print(f"Beklenmeyen hata: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR

    print(f"Requirement ID : {req_id}")
    requirement = " ".join(args.requirement.split())

    try:
        tasks = agent.break_down(requirement)
        print(f"Alt görev sayısı: {len(tasks)}")
        if args.dispatch == "http":
            routes = _distribute_http(agent, requirement, tasks, args.db)
        else:
            routes = agent.dispatch(tasks)
    except Exception as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR

    print_routes(routes)
    print(f"State          : {agent.state}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
