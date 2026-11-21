"""
Aday ajanları veritabanından okur (S2-05).

S2-01'de `agents` tablosuna yazılan yetenek puanları (coding / reasoning /
context) ve S2-06'nın güncellediği `status` alanı, agent_selector'ın
beklediği formata çevrilir. Böylece seçim artık kod içindeki sabit
AGENT_PROFILES listesine değil gerçek ölçüm sonuçlarına dayanır.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.protocol import WORKER_CATEGORIES  # noqa: E402  (S4-02: integration dahil)


def load_worker_agents(conn) -> list[dict]:
    """Worker kategorisindeki tüm ajanları selector formatında döndürür.

    Puanı eksik ajanlar listede kalır; selector onları güvenli şekilde eler.
    """
    placeholders = ",".join("?" for _ in WORKER_CATEGORIES)
    rows = conn.execute(
        f"""SELECT agent_name, category, status, model_name,
                   coding_score, reasoning_score, context_score
            FROM agents
            WHERE category IN ({placeholders})
            ORDER BY id""",
        WORKER_CATEGORIES,
    ).fetchall()
    return [
        {
            "agent_id": r[0],
            "category": r[1],
            "status": r[2],
            "model_name": r[3],
            "skills": {"coding": r[4], "reasoning": r[5], "context": r[6]},
        }
        for r in rows
    ]
