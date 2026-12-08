
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from capability_repository import save_capabilities

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "agents.db"
JSON_PATH = BASE_DIR / "model_eval_zor_sonuclari.json"
# model_eval sonucu kendi klasörüne yazılır; elle kopyalanmasın diye oradan da okunur.
EVAL_PATH = BASE_DIR.parents[2] / "model_eval" / "model_eval_zor_sonuclari.json"

# Agent-to-model assignments (Sprint 2 document, updated in Sprint 5).
# Sprint 5: every agent that writes code uses qwen2.5-coder:7b (the scaffolds, feedback and
# contract tests were validated with it); the Master that writes the plan uses the larger
# qwen3.5:9b-q8_0 (with 4b the analysis JSON was often malformed and tables were lost).
AGENT_MODELS = {
    "agent_esra": "qwen2.5-coder:7b",
    "agent_melisa": "qwen2.5-coder:7b",
    "agent_okan": "qwen2.5-coder:7b",   # testing (was gemma3:4b)
    "agent_merve": "qwen2.5-coder:7b",  # backend (was gemma3:4b)
    "agent_ilayda": "gemma3:4b",  # S4-02 integration: kontroller kodda, model yalnızca öneri yazar
    "agent_melisa_review": "qwen2.5-coder:7b",  # S4-04 code review: Melisa'nın bilgisayarı
    "agent_mahmut": "qwen3.5:9b-q8_0",  # Master (was qwen3.5:4b); not measured in model_eval
}

# A model with no model_eval result is not an error: its name is stored and the scores stay empty
# (the dashboard then says the scores were not measured). All assigned models are measured now.
UNMEASURED_OK: set[str] = set()

# model_eval, düşünme modu kapalı ölçümü "<model> (no-think)" diye etiketler; AGENT_MODELS ise
# Ollama'ya gönderilen gerçek adı tutar. Eşleşme bu eki yok sayar (Sprint 4'te qwen3.5:4b bu yüzden
# yanlış puan göstermişti; Sprint 5'te 9B ölçümü de "(no-think)" etiketiyle geldi).
NO_THINK = " (no-think)"


def _match(models: dict, model_name: str):
    return models.get(model_name) or models.get(model_name + NO_THINK)


def _load(path):
    try:
        with path.open(encoding="utf-8-sig") as file:
            return json.load(file)
    except (OSError, ValueError):
        return []


def import_scores():
    results = _load(JSON_PATH)
    models = {item["model"]: item for item in results}
    # model_eval klasöründeki yeni ölçümler (ör. Master'ın modeli) elle kopyalanmadan alınır;
    # aynı model iki dosyada da varsa db klasöründeki geçerli sayılır.
    for item in _load(EVAL_PATH):
        models.setdefault(item.get("model"), item)
    if not models:
        raise ValueError(f"No model results: {JSON_PATH}")

    # Stop before writing if an assigned model has no test result.
    missing = {m for m in AGENT_MODELS.values() if _match(models, m) is None} - UNMEASURED_OK
    if missing:
        raise ValueError(f"Missing model results: {sorted(missing)}")

    # JSON timestamps are local test times without timezone information.
    # Preserve them as provided instead of assuming UTC.
    with sqlite3.connect(DATABASE_PATH) as conn:
        for agent_name, model_name in AGENT_MODELS.items():
            result = _match(models, model_name)
            if result is None:   # UNMEASURED_OK: model adı yazılır, puanlar boş kalır
                conn.execute("UPDATE agents SET model_name = ?, coding_score = NULL, reasoning_score = NULL, "
                             "context_score = NULL WHERE agent_name = ?", (model_name, agent_name))
                print(f"Updated {agent_name}: {model_name} (not measured, no scores)")
                continue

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
