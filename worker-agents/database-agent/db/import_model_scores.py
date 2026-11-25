
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from capability_repository import save_capabilities

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"
JSON_PATH = BASE_DIR / "model_eval_zor_sonuclari.json"

# Agent-to-model assignments from the Sprint 2 document.
AGENT_MODELS = {
    "agent_esra": "qwen2.5-coder:7b",
    "agent_melisa": "qwen2.5-coder:7b",
    "agent_okan": "gemma3:4b",
    "agent_merve": "gemma3:4b",
    "agent_ilayda": "gemma3:4b",  # S4-02 integration: kontroller kodda, model yalnızca öneri yazar
    "agent_melisa_review": "qwen2.5-coder:7b",  # S4-04 code review: Melisa'nın bilgisayarı
    "agent_mahmut": "qwen3.5:4b (no-think)",
}


def import_scores():
    with JSON_PATH.open(encoding="utf-8-sig") as file:
        results = json.load(file)

    models = {item["model"]: item for item in results}

    # Stop before writing if an assigned model has no test result.
    missing = set(AGENT_MODELS.values()) - set(models)
    if missing:
        raise ValueError(f"Missing model results: {sorted(missing)}")

    # JSON timestamps are local test times without timezone information.
    # Preserve them as provided instead of assuming UTC.
    with sqlite3.connect(DATABASE_PATH) as conn:
        for agent_name, model_name in AGENT_MODELS.items():
            result = models[model_name]

            evaluated_at = datetime.strptime(
                result["tarih"], "%Y-%m-%d %H:%M"
            ).isoformat(sep=" ")

            save_capabilities(
                conn,
                agent_name=agent_name,
                coding_score=result["coding"],
                reasoning_score=result["reasoning"],
                context_score=result["context"],
                model_name=model_name,
                evaluated_at=evaluated_at,
            )

            print(f"Updated {agent_name}: {model_name}")

    print("Model scores imported successfully!")


if __name__ == "__main__":
    import_scores()
