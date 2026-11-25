"""S2-05: Gerçek görev dağıtımı uçtan uca testi.

In-memory SQLite (gerçek schema.sql) + 4 gerçek worker ajan sunucusu kullanır;
Ollama gerekmez (görevler break_down çıktısı formatında elle verilir).
"""
import sqlite3
import sys
from contextlib import ExitStack
from pathlib import Path

import pytest

from agent_helpers import running_agent
from agent_client import HttpAgentClient
from agent_registry import load_worker_agents
from agent_selector import select_agent
from distribution import distribute

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(DB_DIR))
from seed_agents import seed_agents  # noqa: E402

TASKS = [
    {"category": "frontend", "title": "Arayüz", "description": "Ekranlar", "priority": 1,
     "weights": {"coding": 0.7, "reasoning": 0.2, "context": 0.1}},
    {"category": "backend", "title": "API", "description": "Servisler", "priority": 2,
     "weights": {"coding": 0.4, "reasoning": 0.5, "context": 0.1}},
    {"category": "database", "title": "Şema", "description": "Tablolar", "priority": 3,
     "weights": {"coding": 0.2, "reasoning": 0.6, "context": 0.2}},
    {"category": "testing", "title": "Testler", "description": "Birim testler", "priority": 4,
     "weights": {"coding": 0.3, "reasoning": 0.5, "context": 0.2}},
]

# model_eval_zor sonuçlarından (S2-02 / S2-01)
SCORES = {
    "agent_melisa": (79, 73, 73),
    "agent_merve": (76, 73, 73),
    "agent_esra": (79, 73, 73),
    "agent_okan": (76, 73, 73),
}
CATEGORIES = {"agent_melisa": "frontend", "agent_merve": "backend",
              "agent_esra": "database", "agent_okan": "testing"}


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
    seed_agents(c)
    for name, (cod, rea, ctx) in SCORES.items():
        c.execute("UPDATE agents SET coding_score=?, reasoning_score=?, context_score=? "
                  "WHERE agent_name=?", (cod, rea, ctx, name))
    c.commit()
    yield c
    c.close()


def durumlar(conn):
    return dict(conn.execute("SELECT agent_name, status FROM agents"))


def test_seed_agents_tekrar_calisinca_kopya_olusturmaz(conn):
    assert seed_agents(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 7


def test_registry_yalnizca_worker_ajanlari_okur(conn):
    ajanlar = load_worker_agents(conn)
    # master (mahmut) yok; S4-02 integration ve S4-04 review ajanları da worker
    assert {a["agent_id"] for a in ajanlar} == set(CATEGORIES) | {"agent_ilayda", "agent_melisa_review"}
    assert ajanlar[0]["skills"]["coding"] in (76, 79)


def test_uctan_uca_dagitim(conn):
    with ExitStack() as stack:
        ajanlar = {n: stack.enter_context(running_agent(n, c)) for n, c in CATEGORIES.items()}
        endpoints = {n: url for n, (_, url) in ajanlar.items()}
        sonuc = distribute(conn, "Online kütüphane sistemi", TASKS,
                           send=HttpAgentClient(endpoints, timeout=3), endpoints=endpoints)
        kuyruklar = {n: a.list_tasks() for n, (a, _) in ajanlar.items()}

    assert sonuc["sent"] == 4 and sonuc["failed"] == 0
    assert [r["target_agent"] for r in sonuc["routes"]] == list(CATEGORIES)
    # Her ajan kendi kategorisindeki görevi aldı
    for name, category in CATEGORIES.items():
        assert len(kuyruklar[name]) == 1
        assert kuyruklar[name][0]["category"] == category
    # DB kayıtları (S2-01 şeması)
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE status='in_progress'").fetchone()[0] == 4
    assert conn.execute(
        "SELECT COUNT(*) FROM task_routing WHERE dispatch_status='sent'").fetchone()[0] == 4
    req_json = conn.execute(
        "SELECT requirements_json FROM tasks WHERE category='frontend'").fetchone()[0]
    assert '"coding": 0.7' in req_json
    # Görev alan ajanlar busy (S2-06)
    assert all(durumlar(conn)[n] == "busy" for n in CATEGORIES)


def test_kapali_ajan_secilmez_gorev_failed_kaydedilir(conn):
    with ExitStack() as stack:
        acik = {n: stack.enter_context(running_agent(n, c))
                for n, c in CATEGORIES.items() if n != "agent_esra"}
        endpoints = {n: url for n, (_, url) in acik.items()}
        endpoints["agent_esra"] = "http://127.0.0.1:9"  # kapalı ajan
        sonuc = distribute(conn, "Online kütüphane sistemi", TASKS,
                           send=HttpAgentClient(endpoints, timeout=2), endpoints=endpoints)

    assert sonuc["sent"] == 3 and sonuc["failed"] == 1
    db_route = [r for r in sonuc["routes"] if r["task"].task_type == "database"][0]
    assert db_route["target_agent"] is None
    assert "uygun" in db_route["error"]
    assert durumlar(conn)["agent_esra"] == "offline"
    row = conn.execute(
        """SELECT tr.dispatch_status, tr.error_message FROM task_routing tr
           JOIN tasks t ON t.id = tr.task_id WHERE t.category='database'""").fetchone()
    assert row[0] == "failed" and "uygun" in row[1]


def test_mesgul_ajana_yeni_gorev_verilmez(conn):
    with ExitStack() as stack:
        ajanlar = {n: stack.enter_context(running_agent(n, c)) for n, c in CATEGORIES.items()}
        endpoints = {n: url for n, (_, url) in ajanlar.items()}
        client = HttpAgentClient(endpoints, timeout=3)
        distribute(conn, "Birinci gereksinim metni", TASKS, send=client, endpoints=endpoints)
        ikinci = distribute(conn, "İkinci gereksinim metni", TASKS, send=client, endpoints=endpoints)
    # Ajanlar heartbeat'te "busy" bildirir -> S2-04 kuralı: yalnızca online ajan seçilir
    assert ikinci["sent"] == 0 and ikinci["failed"] == 4


def test_selector_s2_03_agirliklarini_kullanir():
    ajanlar = [
        {"agent_id": "kodcu", "category": "backend", "status": "online",
         "skills": {"coding": 95, "reasoning": 60, "context": 60}},
        {"agent_id": "dusunur", "category": "backend", "status": "online",
         "skills": {"coding": 60, "reasoning": 95, "context": 60}},
    ]
    sonuc = select_agent("backend", agents=ajanlar,
                         weights={"coding": 0.2, "reasoning": 0.7, "context": 0.1})
    assert sonuc.agent_id == "dusunur"
    assert sonuc.score == pytest.approx(60 * 0.2 + 95 * 0.7 + 60 * 0.1)
    # Ağırlık yoksa task_type (varsayılan coding) baskın kabul edilir
    assert select_agent("backend", agents=ajanlar).agent_id == "kodcu"


def test_gecersiz_agirlik_varsayilana_duser():
    ajanlar = [{"agent_id": "a", "category": "testing", "status": "online",
                "skills": {"coding": 70, "reasoning": 70, "context": 70}}]
    sonuc = select_agent("testing", agents=ajanlar, weights={"hiz": 1.0})
    assert sonuc.agent_id == "a" and sonuc.score == pytest.approx(70.0)
