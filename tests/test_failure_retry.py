"""S4-05 Adım 3: geçici hatalarda görevi aynı ajana artan beklemeyle yeniden gönderme.

Birim: failure_tracking.schedule_retry / due_retries, retry.backoff_delay,
       failure_types.classify_failure (rol doğrulama mesajları)
Uçtan uca (panel + 4 yerel ajan, start.py gibi): kartın "Done when" şartı
  - Ollama kapalıyken görev yeniden denenir, açılınca kendiliğinden düzelir
  - görev sırasında kapanan ajan yakalanır, ajan açılınca görev devam eder
  - model eksikse yeniden denenmez, panelde "ollama pull <model>" ipucu görünür
  - hak bitince görev ve bağımlıları failed olur
"""
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from control_center import ControlCenter
from failure_tracking import due_retries, mark_retry_sent, retries_used, schedule_retry
from failure_types import (LLM_UNREACHABLE, TIMEOUT, VALIDATION_FAILED, AGENT_OFFLINE,
                           classify_failure)
from llm_client import LLMError
from migrate_failure_type import add_failure_type
from retry import backoff_delay

from test_communication_flow import (CATEGORIES, _bos_port, bekle, db_path,  # noqa: F401
                                     gorev_durumlari, panel)

SCHEMA = (Path(__file__).resolve().parent.parent
          / "worker-agents" / "database-agent" / "db" / "schema.sql")
T0 = datetime(2026, 11, 19, 12, 0, 0)


# ---------------------------------------------------------------- birim

def kur():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_failure_type(c)
    c.execute("INSERT INTO requirements (requirement_text) VALUES ('x')")
    c.execute("INSERT INTO agents (agent_name, category) VALUES ('a1', 'database')")
    c.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description, status)"
              " VALUES ('t1', 1, 'database', 'T', 'D', 'failed')")
    c.execute("INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, sent_at)"
              " VALUES (1, 1, '{\"task_id\": \"t1\"}', 'sent', '2026-11-19T11:59:00')")
    c.commit()
    return c


def rotalar(c):
    return c.execute("SELECT dispatch_status, failure_type, retry_at FROM task_routing ORDER BY id"
                     ).fetchall()


def test_bekleme_ikiye_katlanir():
    assert [backoff_delay(n, 10) for n in (1, 2, 3)] == [10, 20, 40]


def test_yeniden_deneme_ilk_rotayi_ezmez():
    c = kur()
    planned = schedule_retry(c, 1, LLM_UNREACHABLE, 10, now=T0)
    assert planned["retry_at"] == "2026-11-19T12:00:10"
    assert rotalar(c) == [("failed", LLM_UNREACHABLE, None),
                          ("pending", None, "2026-11-19T12:00:10")]
    assert c.execute("SELECT status FROM tasks").fetchone()[0] == "in_progress"
    assert retries_used(c, 1) == 1


def test_zamani_gelmeyen_deneme_gonderilmez():
    c = kur()
    schedule_retry(c, 1, TIMEOUT, 10, now=T0)
    assert due_retries(c, now=T0 + timedelta(seconds=5)) == []
    due = due_retries(c, now=T0 + timedelta(seconds=10))
    assert [(d["agent_name"], d["payload"]) for d in due] == [("a1", {"task_id": "t1"})]
    mark_retry_sent(c, due[0]["routing_id"], now=T0)
    assert due_retries(c, now=T0 + timedelta(hours=1)) == []
    assert rotalar(c)[-1][0] == "sent"


@pytest.mark.parametrize("metin, tur", [
    ("3 denemede geçerli kod üretilemedi; son sebep: GET /books connection refused",
     VALIDATION_FAILED),
    ("3 denemede geçerli arayüz üretilemedi; son sebep: timeout", VALIDATION_FAILED),
    ("Görev çalıştırılırken hata: Ollama'ya bağlanılamadı. Ollama açık mı?", LLM_UNREACHABLE),
    ("agent_esra ajanına ulaşılamadı: connection error", AGENT_OFFLINE),
])
def test_rol_mesajlari_dogru_siniflandirilir(metin, tur):
    assert classify_failure(metin) == tur


# ---------------------------------------------------------------- uçtan uca

@pytest.fixture
def sistem(db_path):  # noqa: F811
    endpoints = {n: f"http://127.0.0.1:{_bos_port()}" for n in CATEGORIES}
    cc = ControlCenter(db_path, endpoints=endpoints, poll_interval=0.1)
    cc.retry_backoff = 0.3   # testte 10 sn yerine
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cc.master_url = f"http://127.0.0.1:{srv.server_port}"
    try:
        assert sorted(cc.start_local_agents()) == sorted(CATEGORIES)
        cc.poll_once()
        yield cc
    finally:
        cc.shutdown()
        srv.shutdown()
        srv.server_close()
        panel.RequirementHandler.control = None


def roller(cc, database_run):
    """database rolü verilen fonksiyon, diğerleri hemen başarılı. Ajan kapatılıp
    açılınca yeni çalıştırıcıya da aynı roller verilir."""
    def loader(category):
        if category == "database":
            return SimpleNamespace(run=database_run)
        return SimpleNamespace(run=lambda t, c, l: {"status": "done", "files": {}})

    def hazirla(local):
        local.runner.role_loader = loader
        local.runner.llm_factory = lambda model: None

    for local in cc.local.values():
        hazirla(local)
        eski = local.start

        def start(local=local, eski=eski):
            eski()
            hazirla(local)
        local.start = start


def olaylar(cc, kind):
    return [e for e in cc.events.since(0) if e["kind"] == kind]


def rota_turleri(db_path, category="database"):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            """SELECT tr.dispatch_status, tr.failure_type FROM task_routing tr
               JOIN tasks t ON t.id = tr.task_id WHERE t.category = ? ORDER BY tr.id""",
            (category,)).fetchall()


GEREKSINIM = "Online kütüphane sistemi geliştir"


def test_ollama_acilinca_kendiliginden_duzelir(sistem, db_path):
    cc = sistem
    cagri = {"n": 0}

    def database_run(task, context, llm):
        cagri["n"] += 1
        if cagri["n"] == 1:  # ilk denemede Ollama kapalı
            raise LLMError("Ollama'ya bağlanılamadı. Ollama açık mı?")
        return {"status": "done", "files": {"database/schema.sql": "CREATE TABLE b(id INT);"}}

    roller(cc, database_run)
    cc.start_polling()
    cc.run(GEREKSINIM, mode="ollama_yok")  # görev bölme sahte LLM, roller "gerçek" modda
    assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"done"}, sure=15)
    assert cagri["n"] == 2
    retry = olaylar(cc, "retry")
    assert "[llm_unreachable]" in retry[0]["message"] and "(1/3)" in retry[0]["message"]
    assert rota_turleri(db_path) == [("failed", "llm_unreachable"), ("sent", None)]


def test_kapanan_ajan_acilinca_gorev_devam_eder(sistem, db_path):
    cc = sistem
    cc.retry_backoff = 1.0
    birak = threading.Event()
    cagri = {"n": 0}

    def database_run(task, context, llm):
        cagri["n"] += 1
        if cagri["n"] == 1:
            birak.wait(20)  # ajan bu görevi yaparken kapatılacak
            return {"status": "failed", "error": "eski deneme"}
        return {"status": "done", "files": {"database/schema.sql": "CREATE TABLE b(id INT);"}}

    roller(cc, database_run)
    cc.start_polling()
    try:
        cc.run(GEREKSINIM, mode="ollama_yok")
        assert bekle(lambda: cagri["n"] == 1)
        cc.set_power("agent_esra", False)  # görev sırasında kapandı
        # 15 dk zaman aşımı beklenmeden, 3 yoklamada agent_offline
        assert bekle(lambda: any("[agent_offline]" in e["message"] for e in olaylar(cc, "retry")),
                     sure=30)
        assert gorev_durumlari(db_path)["backend"] == "pending"  # bağımlılar bekliyor
        cc.set_power("agent_esra", True)  # yeniden açıldı
        assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"done"}, sure=25)
    finally:
        birak.set()
    turler = rota_turleri(db_path)
    assert turler[0] == ("failed", "agent_offline") and turler[-1] == ("sent", None)


def test_model_eksikse_yeniden_denenmez(sistem, db_path):
    cc = sistem
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE agents SET model_name = 'gemma3:4b' WHERE agent_name = 'agent_esra'")

    def database_run(task, context, llm):
        raise LLMError("model 'gemma3:4b' not found, try pulling it first")

    roller(cc, database_run)
    cc.start_polling()
    cc.run(GEREKSINIM, mode="ollama_yok")
    assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"failed"}, sure=30)
    assert olaylar(cc, "retry") == []
    assert bekle(lambda: rota_turleri(db_path)[0][1] == "model_missing")
    with sqlite3.connect(db_path) as conn:
        hata = conn.execute(
            """SELECT error_message FROM task_results r JOIN tasks t ON t.id = r.task_id
               WHERE t.category = 'database'""").fetchone()[0]
    assert "ollama pull gemma3:4b" in hata and "agent_esra" in hata


def test_hak_bitince_basarisiz_olur(sistem, db_path):
    cc = sistem
    cc.max_retries = 2
    cc.retry_backoff = 0.1
    cc.max_reassignments = 0  # S4-05 testi: yeniden atama (S4-06) kapalı

    def database_run(task, context, llm):
        raise LLMError("Ollama'ya bağlanılamadı. Ollama açık mı?")

    roller(cc, database_run)
    cc.start_polling()
    cc.run(GEREKSINIM, mode="ollama_yok")
    assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"failed"}, sure=15)
    assert bekle(lambda: [t for _, t in rota_turleri(db_path)] == ["llm_unreachable"] * 3)
    assert any("hakkı bitti" in e["message"] for e in olaylar(cc, "error"))


def test_yavas_ama_acik_ajan_kayip_sayilmaz(sistem, db_path, monkeypatch):
    """Yoklamalar zaman aşımına uğrasa da (Windows'ta localhost yavaş olabilir) ajan
    ikinci, uzun kontrolde cevap veriyorsa görev agent_offline sayılmaz."""
    import control_center as cc_mod
    cc = sistem
    birak = threading.Event()
    roller(cc, lambda t, c, l: (birak.wait(20), {"status": "done", "files": {}})[1])
    gercek = cc_mod.check_agent

    def yavas(url, timeout=3):
        return "offline" if timeout < 5 else gercek(url, timeout=timeout)
    monkeypatch.setattr(cc_mod, "check_agent", yavas)
    try:
        cc.run(GEREKSINIM, mode="ollama_yok")
        assert bekle(lambda: gorev_durumlari(db_path).get("database") == "in_progress")
        for _ in range(5):
            cc.poll_once()
        assert gorev_durumlari(db_path)["database"] == "in_progress"
        assert olaylar(cc, "retry") == []
    finally:
        birak.set()
