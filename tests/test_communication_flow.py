"""S3-05: Master <-> Agent iletişim akışı testleri.

Görev ajana gider (TASK_ASSIGN), ajan kabul eder (TASK_ACK), görevi rolüyle
çalıştırır ve sonucu Master'a bildirir (TASK_RESULT); Master görevi done / failed
yapar, zaman aşımına uğrayanı failed sayar.

Ollama gerekmez: LLM ve roller sahte nesnelerle değiştirilir.
"""
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from agent_helpers import running_agent, WorkerAgent
from control_center import ControlCenter
from result_receiver import ResultError, expire_overdue, receive_result
from shared import protocol
from task_runner import TaskRunner, load_role, run_role, run_with_retries

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(DB_DIR))
sys.path.insert(0, str(ROOT / "requirements-service"))
from seed_agents import seed_agents  # noqa: E402
import server as panel  # noqa: E402

CATEGORIES = {"agent_melisa": "frontend", "agent_merve": "backend",
              "agent_esra": "database", "agent_okan": "testing",
              "agent_ilayda": "integration"}


# ---------------------------------------------------------------- yardımcılar
def gorev(task_id="t1", category="database", context=None):
    return protocol.make_task_assign(task_id, category, "Şema", "Kütüphane şeması",
                                     context=context)


class SahteLLM:
    """Sırayla verilen cevapları döndürür, gelen prompt'ları kaydeder."""

    def __init__(self, *cevaplar):
        self.cevaplar = list(cevaplar)
        self.promptlar = []

    def generate(self, prompt, json_mode=True):
        assert json_mode is False, "kod üretirken JSON zorlaması kapalı olmalı"
        self.promptlar.append(prompt)
        return self.cevaplar.pop(0)


def sql_rolu():
    """build_prompt + validate sunan küçük bir rol (database ajanı gibi)."""
    def build_prompt(task, context, previous_error=None):
        return f"{context.get('requirement')} | {task['title']} | hata: {previous_error}"

    def validate(code, context):
        ok = "CREATE TABLE" in code.upper()
        return SimpleNamespace(ok=ok, reason="" if ok else "CREATE TABLE yok",
                               details={"tables": 1} if ok else {})

    return SimpleNamespace(OUTPUT_FILE="database/schema.sql",
                           build_prompt=build_prompt, validate=validate)


class SahteYanit:
    def __init__(self, status_code, text=""):
        self.status_code, self.text = status_code, text


def runner(agent, role=None, llm=None, **kwargs):
    return TaskRunner(agent, llm_factory=lambda model: llm,
                      role_loader=lambda category: role, mock_delay=0, retry_wait=0,
                      **kwargs)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "agents.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
        conn.execute("UPDATE agents SET coding_score=75, reasoning_score=75, context_score=75")
    return path


def gorev_kaydet(conn, task_id="t1", agent="agent_esra", category="database",
                 dispatch="sent", status="in_progress", sent_at=None):
    req = conn.execute("INSERT INTO requirements (requirement_text) VALUES ('Kütüphane')").lastrowid
    row = conn.execute(
        "INSERT INTO tasks (task_id, requirement_id, category, title, description, status) "
        "VALUES (?, ?, ?, 'Şema', 'Kütüphane şeması', ?)", (task_id, req, category, status)).lastrowid
    agent_id = conn.execute("SELECT id FROM agents WHERE agent_name = ?", (agent,)).fetchone()[0]
    conn.execute("INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, sent_at) "
                 "VALUES (?, ?, '{}', ?, ?)",
                 (row, agent_id, dispatch, sent_at or datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def durum(conn, task_id="t1"):
    return conn.execute(
        "SELECT t.status, tr.error_message FROM tasks t JOIN task_routing tr ON tr.task_id = t.id "
        "WHERE t.task_id = ?", (task_id,)).fetchone()


def _bos_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def bekle(kosul, sure=10.0):
    son = time.monotonic() + sure
    while time.monotonic() < son:
        if kosul():
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------- protokol
def test_task_assign_context_istege_bagli():
    assert "context" not in gorev()
    msg = gorev(context={"requirement": "Kütüphane", "llm": "mock"})
    assert msg["context"]["llm"] == "mock"
    bozuk = dict(msg, context="metin")
    with pytest.raises(protocol.ProtocolError, match="context"):
        protocol.validate_message(bozuk)


def test_task_result_dosyalari_tasir_ve_dogrular():
    msg = protocol.make_task_result("t1", "agent_esra", "done",
                                    files={"database/schema.sql": "CREATE TABLE a (id INT);"},
                                    summary="1 tablo", attempts=1, model_name="qwen2.5-coder:7b")
    assert msg["files"]["database/schema.sql"].startswith("CREATE")
    with pytest.raises(protocol.ProtocolError, match="files"):
        protocol.validate_message(dict(msg, files={"a.py": 5}))
    with pytest.raises(protocol.ProtocolError, match="sonuç durumu"):
        protocol.make_task_result("t1", "agent_esra", "bitti")


# ---------------------------------------------------------------- ajan kuyruğu
def test_next_task_gorevi_kuyrukta_birakir_finish_cikarir():
    agent = WorkerAgent("agent_esra", "database")
    assert agent.next_task(timeout=0.01) is None
    agent.receive_task(gorev())
    assert agent.next_task(timeout=0.01)["task_id"] == "t1"
    assert agent.status == "busy"  # çalışırken meşgul görünür
    assert agent.finish_task("t1", {"task_id": "t1"}) is True
    assert agent.status == "online" and agent.list_results() == [{"task_id": "t1"}]


def test_next_task_yeni_gorev_gelince_uyanir():
    agent = WorkerAgent("agent_esra", "database")
    threading.Timer(0.1, agent.receive_task, args=(gorev(),)).start()
    t0 = time.monotonic()
    assert agent.next_task(timeout=5)["task_id"] == "t1"
    assert time.monotonic() - t0 < 2


# ---------------------------------------------------------------- görevi çalıştırma
def test_ortak_dongu_hatayi_modele_soyleyip_yeniden_dener():
    llm = SahteLLM("bir şema yazamadım", "```sql\nCREATE TABLE books (id INTEGER);\n```")
    out = run_with_retries(sql_rolu(), {"title": "Şema"}, {"requirement": "Kütüphane"}, llm)
    assert out["status"] == "done" and out["attempts"] == 2
    assert out["files"] == {"database/schema.sql": "CREATE TABLE books (id INTEGER);"}
    assert "hata: CREATE TABLE yok" in llm.promptlar[1]  # sebep ikinci prompt'ta


def test_ortak_dongu_deneme_bitince_failed():
    out = run_with_retries(sql_rolu(), {"title": "Şema"}, {}, SahteLLM("x", "y", "z"))
    assert out["status"] == "failed" and "CREATE TABLE yok" in out["error"]


def test_run_fonksiyonu_olan_rol_dogrudan_cagrilir():
    rol = SimpleNamespace(run=lambda task, context, llm: {"status": "done", "files": {}, "x": 1})
    assert run_role(rol, {}, {}, None)["x"] == 1


def test_backend_rolu_dosyadan_yuklenir():
    rol = load_role("backend")
    assert rol.CATEGORY == "backend" and callable(rol.run)
    assert load_role("olmayan") is None


def test_execute_basarili_sonuc_mesaji():
    agent = WorkerAgent("agent_esra", "database", model_name="qwen2.5-coder:7b")
    llm = SahteLLM("```sql\nCREATE TABLE books (id INTEGER);\n```")
    sonuc = runner(agent, sql_rolu(), llm).execute(gorev(context={"requirement": "Kütüphane"}))
    protocol.validate_message(sonuc, expected_type=protocol.TASK_RESULT)
    assert sonuc["status"] == "done" and sonuc["agent_name"] == "agent_esra"
    assert sonuc["files"] == {"database/schema.sql": "CREATE TABLE books (id INTEGER);"}
    assert sonuc["model_name"] == "qwen2.5-coder:7b" and sonuc["details"] == {"tables": 1}
    assert sonuc["duration_ms"] >= 0 and sonuc["started_at"] and sonuc["finished_at"]
    assert "Kütüphane" in llm.promptlar[0]  # context role ulaştı


def test_execute_rol_yoksa_failed():
    sonuc = runner(WorkerAgent("agent_melisa", "frontend")).execute(gorev(category="frontend"))
    assert sonuc["status"] == "failed" and "frontend-agent/role.py" in sonuc["error"]


def test_execute_rol_hatasi_ajani_durdurmaz():
    def patlayan(task, context, llm):
        raise ConnectionError("Ollama kapalı")
    sonuc = runner(WorkerAgent("agent_esra", "database"),
                   SimpleNamespace(run=patlayan)).execute(gorev())
    assert sonuc["status"] == "failed" and "Ollama kapalı" in sonuc["error"]


def test_sahte_modda_llm_cagrilmaz():
    def cagrilmamali(category):
        raise AssertionError("sahte modda rol yüklenmemeli")
    r = TaskRunner(WorkerAgent("agent_esra", "database"), role_loader=cagrilmamali, mock_delay=0)
    sonuc = r.execute(gorev(context={"llm": "mock"}))
    assert sonuc["status"] == "done" and "Sahte LLM" in sonuc["summary"]


# ---------------------------------------------------------------- Master'a bildirme
def test_deliver_ag_hatasinda_yeniden_dener():
    cagrilar = []

    def post(url, json, timeout):
        cagrilar.append(url)
        if len(cagrilar) < 3:
            raise requests.ConnectionError("master kapalı")
        return SahteYanit(200)

    r = runner(WorkerAgent("agent_esra", "database"), master_url="http://master:8000", post=post)
    assert r.deliver({"task_id": "t1"}) is True
    assert cagrilar == ["http://master:8000/api/results"] * 3


def test_deliver_gorev_henuz_kayitli_degilse_404_yeniden_dener():
    yanitlar = [SahteYanit(404, "Görev bulunamadı"), SahteYanit(200)]
    r = runner(WorkerAgent("agent_esra", "database"), master_url="http://master:8000",
               post=lambda url, json, timeout: yanitlar.pop(0))
    assert r.deliver({"task_id": "t1"}) is True and yanitlar == []


def test_deliver_master_reddederse_tekrar_denemez():
    cagrilar = []

    def post(url, json, timeout):
        cagrilar.append(url)
        return SahteYanit(409, "başka ajana atanmış")

    r = runner(WorkerAgent("agent_esra", "database"), master_url="http://master:8000", post=post)
    assert r.deliver({"task_id": "t1"}) is False and len(cagrilar) == 1


def test_run_once_sonucu_gonderir_ve_kuyrugu_bosaltir():
    gonderilen = []
    agent = WorkerAgent("agent_esra", "database")
    agent.receive_task(gorev())
    r = runner(agent, sql_rolu(), SahteLLM("CREATE TABLE a (id INT);"),
               master_url="http://master:8000",
               post=lambda url, json, timeout: gonderilen.append(json) or SahteYanit(200))
    sonuc = r.run_once(timeout=0.1)
    assert sonuc["status"] == "done" and gonderilen == [sonuc]
    assert agent.list_tasks() == [] and agent.status == "online"
    assert r.run_once(timeout=0.01) is None


def test_ajan_sunucusu_results_endpointi():
    with running_agent("agent_esra", "database") as (agent, url):
        agent.finish_task("t0", {"task_id": "t0", "status": "done"})
        r = requests.get(f"{url}/results", timeout=3)
    assert r.json()["results"] == [{"task_id": "t0", "status": "done"}]


# ---------------------------------------------------------------- Master tarafı
def test_receive_result_gorevi_done_yapar(db_path):
    with sqlite3.connect(db_path) as conn:
        gorev_kaydet(conn)
        info = receive_result(conn, protocol.make_task_result(
            "t1", "agent_esra", "done", files={"database/schema.sql": "CREATE TABLE a (id INT);"}))
        assert info["recorded"] is True and info["files"] == ["database/schema.sql"]
        assert durum(conn) == ("done", None)


def test_receive_result_failed_sebebi_yazar(db_path):
    with sqlite3.connect(db_path) as conn:
        gorev_kaydet(conn)
        receive_result(conn, protocol.make_task_result("t1", "agent_esra", "failed",
                                                       error="şema çalışmadı"))
        assert durum(conn) == ("failed", "şema çalışmadı")


def test_receive_result_tekrar_gelen_sonucu_yok_sayar(db_path):
    with sqlite3.connect(db_path) as conn:
        gorev_kaydet(conn)
        receive_result(conn, protocol.make_task_result("t1", "agent_esra", "done"))
        info = receive_result(conn, protocol.make_task_result("t1", "agent_esra", "failed",
                                                              error="geç"))
        assert info["recorded"] is False and durum(conn) == ("done", None)


def test_receive_result_hatali_durumlar(db_path):
    with sqlite3.connect(db_path) as conn:
        gorev_kaydet(conn)
        gorev_kaydet(conn, task_id="t2", dispatch="failed", status="failed")
        gorev_kaydet(conn, task_id="t3", dispatch="pending", status="pending")
        with pytest.raises(ResultError) as e:
            receive_result(conn, protocol.make_task_result("yok", "agent_esra", "done"))
        assert e.value.status == 404
        with pytest.raises(ResultError) as e:
            receive_result(conn, protocol.make_task_result("t1", "agent_okan", "done"))
        assert e.value.status == 409
        with pytest.raises(ResultError) as e:
            receive_result(conn, protocol.make_task_result("t3", "agent_esra", "done"))
        assert e.value.status == 409
        with pytest.raises(protocol.ProtocolError):
            receive_result(conn, {"type": "TASK_RESULT"})


def test_zaman_asimi_gorevi_failed_yapar(db_path):
    eski = (datetime.now() - timedelta(seconds=1000)).isoformat(timespec="seconds")
    with sqlite3.connect(db_path) as conn:
        gorev_kaydet(conn, task_id="eski", sent_at=eski)
        gorev_kaydet(conn, task_id="yeni")
        expired = expire_overdue(conn, timeout_s=900)
        assert [e["task_id"] for e in expired] == ["eski"]
        st, err = durum(conn, "eski")
        assert st == "failed" and "Zaman aşımı" in err
        assert durum(conn, "yeni")[0] == "in_progress"
        # zaman aşımından sonra gelen sonuç görevi değiştirmez
        info = receive_result(conn, protocol.make_task_result("eski", "agent_esra", "done"))
        assert info["recorded"] is False


# ---------------------------------------------------------------- uçtan uca
@pytest.fixture
def sistem(db_path):
    """Panel sunucusu + bu bilgisayarda çalışan 4 ajan (start.py'nin yaptığı gibi)."""
    endpoints = {n: f"http://localhost:{_bos_port()}" for n in CATEGORIES}
    cc = ControlCenter(db_path, endpoints=endpoints)
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cc.master_url = f"http://127.0.0.1:{srv.server_port}"
    try:
        assert sorted(cc.start_local_agents()) == sorted(CATEGORIES)
        for local in cc.local.values():
            local.runner.mock_delay = 0.2
        cc.poll_once()
        yield cc, f"{cc.master_url}/api"
    finally:
        cc.shutdown()
        srv.shutdown()
        srv.server_close()
        panel.RequirementHandler.control = None


def gorev_durumlari(db_path):
    with sqlite3.connect(db_path) as conn:
        return dict(conn.execute("SELECT category, status FROM tasks"))


def test_uctan_uca_gorev_tamamlanir_ve_ajan_cevrimici_olur(sistem, db_path):
    cc, api = sistem
    sonuc = cc.run("Online kütüphane sistemi geliştir", mode="mock")
    # S3-07: önce yalnızca database gider; diğerleri sonuç geldikçe sırayla gönderilir
    # S4-02: yapım beş adımdır, integration en son
    assert sonuc["sent"] == 1 and sonuc["waiting"] == 4
    assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"done"})
    olaylar = [e for e in cc.events.since(0) if e["kind"] == "result"]
    assert len(olaylar) == 5 and all(e["detail"]["status"] == "done" for e in olaylar)
    assert "integration" in olaylar[-1]["message"]
    assert all("TASK_RESULT" in e["message"] for e in olaylar)
    assert bekle(lambda: all(l.queue_size() == 0 for l in cc.local.values()))
    cc.poll_once()
    assert all(cc.status[n] == "online" for n in CATEGORIES)
    s = requests.Session()
    s.trust_env = False
    gorevler = s.get(f"{api}/tasks", timeout=5).json()
    assert {g["status"] for g in gorevler} == {"done"}


def test_uctan_uca_rol_yoksa_gorev_failed_olur(sistem, db_path):
    cc, _ = sistem
    backend_context = {}

    def rol(category):  # gerçek mod; roller sahte: sadece database ve backend'in rolü var
        if category == "database":
            return SimpleNamespace(run=lambda t, ctx, llm: {
                "status": "done", "files": {"database/schema.sql": "CREATE TABLE books (id INT);"}})
        if category == "backend":
            def run(t, ctx, llm):
                backend_context.update(ctx)
                return {"status": "done", "files": {"backend/app.py": "print(1)"}}
            return SimpleNamespace(run=run)
        return None

    for local in cc.local.values():
        local.runner.role_loader = rol
        local.runner.llm_factory = lambda model: None
    cc.run("Online kütüphane sistemi geliştir", mode="ollama_yok")
    assert bekle(lambda: not ({"in_progress", "pending"} & set(gorev_durumlari(db_path).values())))
    durumlar = gorev_durumlari(db_path)
    assert durumlar["database"] == "done" and durumlar["backend"] == "done"
    assert durumlar["frontend"] == "failed" and durumlar["testing"] == "failed"
    # S3-05 + S3-07: backend, database'in ürettiği şemayı ve gereksinimi context ile aldı
    assert backend_context["files"]["database/schema.sql"].startswith("CREATE TABLE")
    assert backend_context["requirement"] == "Online kütüphane sistemi geliştir"
    assert backend_context["llm"] == "ollama_yok"


def test_uctan_uca_database_basarisizsa_zincir_durur(sistem, db_path):
    cc, _ = sistem
    for local in cc.local.values():  # hiçbir rol yok: database failed olur
        local.runner.role_loader = lambda c: None
        local.runner.llm_factory = lambda model: None
    cc.run("Online kütüphane sistemi geliştir", mode="ollama_yok")
    assert bekle(lambda: set(gorev_durumlari(db_path).values()) == {"failed"})
    with sqlite3.connect(db_path) as conn:
        hatalar = dict(conn.execute(
            "SELECT t.category, tr.error_message FROM tasks t JOIN task_routing tr ON tr.task_id = t.id"))
    assert "Bağımlı olduğu görev başarısız oldu" in hatalar["backend"]


def test_api_results_hatali_istekleri_reddeder(sistem):
    _, api = sistem
    s = requests.Session()
    s.trust_env = False
    assert s.post(f"{api}/results", json={"type": "TASK_RESULT"}, timeout=5).status_code == 400
    r = s.post(f"{api}/results", json=protocol.make_task_result("yok", "agent_esra", "done"),
               timeout=5)
    assert r.status_code == 404
