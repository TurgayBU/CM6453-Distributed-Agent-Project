"""
Master Agent - Main entry point
Responsible: ...

Kullanım:
    python main.py "gereksinim metni"
    python main.py --mock "gereksinim metni"   # Ollama ve gerçek DB olmadan
"""
import argparse
import json
import logging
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


class MockLLM:
    """Ollama gerektirmeyen sahte LLM istemcisi."""

    def generate(self, prompt: str) -> str:
        return json.dumps({"tasks": [
            {"category": "frontend", "title": "Arayüz iskeleti",
             "description": "Ana sayfa ve gereksinim formu", "priority": 2},
            {"category": "backend", "title": "REST API",
             "description": "Temel endpoint'ler ve iş mantığı", "priority": 1},
            {"category": "database", "title": "Veritabanı şeması",
             "description": "Tablolar ve ilişkiler", "priority": 1},
            {"category": "testing", "title": "Birim testleri",
             "description": "pytest ile temel testler", "priority": 3},
        ]}, ensure_ascii=False)


class InMemoryDB:
    """`DatabaseInterface` için bellek içi sahte DB (S1-08 gelene kadar)."""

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
        )
    # Gerçek DB (S1-08) henüz yok: her iki modda da bellek içi DB kullanılır.
    return master_agent.MasterAgent(llm_client=llm, db=InMemoryDB(), config=shared_config)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Master Agent: gereksinimi al ve işle.")
    parser.add_argument("requirement", help="Gereksinim metni")
    parser.add_argument("--mock", action="store_true",
                        help="Sahte LLM ve bellek içi DB kullan (Ollama gerekmez)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Logları göster (INFO)")
    return parser.parse_args(argv)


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
    print(f"State          : {agent.state}")

    try:
        tasks = agent.break_down(args.requirement)
    except Exception as exc:
        print(f"Görev bölme hatası: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR

    print(f"State          : {agent.state}")
    print(f"Alt görev sayısı: {len(tasks)}")
    for t in tasks:
        print(f"  - [{t['category']}] {t['title']}")

    try:
        agent.dispatch(tasks)
    except Exception as exc:
        print(f"Gönderim hatası: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_ERROR

    print(f"State          : {agent.state}")
    for r in agent.last_routes:
        print(f"  {r['target_agent']:<20} {r['send_status']}")

    if agent.state != "done":
        return EXIT_RUNTIME_ERROR
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())