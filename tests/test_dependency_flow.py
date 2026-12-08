"""S3-07: bağımlılık sırasının dağıtımda uygulanması ve sonuç akışı.

break_down -> dispatch (bağımlı görev bekler) -> save_run (task_dependencies)
-> TASK_RESULT -> save_task_result -> sırası gelen görev gönderilir.
"""
import copy
import json
import sqlite3
from pathlib import Path

import pytest

from db_writer import ready_tasks, save_result, save_run, save_task_result
from dispatcher import dispatch
from distribution import dispatch_ready, handle_result
from shared.protocol import ProtocolError, make_task_result
from task_breakdown import break_down
from task_dependencies import add_dependencies

SCHEMA = (
    Path(__file__).resolve().parent.parent
    / "worker-agents" / "database-agent" / "db" / "schema.sql"
)

W = {"coding": 0.4, "reasoning": 0.4, "context": 0.2}
TASKS = [
    {"category": "frontend", "title": "Arayüz", "description": "x", "priority": 1, "weights": W},
    {"category": "backend", "title": "API", "description": "x", "priority": 2, "weights": W},
    {"category": "database", "title": "Şema", "description": "x", "priority": 3, "weights": W},
    {"category": "testing", "title": "Testler", "description": "x", "priority": 4, "weights": W},
]


def gorevler():
    return add_dependencies(copy.deepcopy(TASKS))


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.execute("PRAGMA foreign_keys = ON")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    yield c
    c.close()


def calistir(conn, send=None):
    """Görevleri dağıtıp kaydeder; (requirement_id, {kategori: task_id}, routes)."""
    tasks = gorevler()
    routes = dispatch(tasks, send=send) if send else dispatch(tasks)
    req_id = save_run(conn, "Kütüphane sistemi", tasks, routes)
    return req_id, {r["task"].task_type: r["task"].task_id for r in routes}, routes


def durum(conn):
    return dict(conn.execute("SELECT category, status FROM tasks"))


# ---------------------------------------------------------------- task_breakdown

class SiraliLLM:
    def __init__(self, *cevaplar):
        self.cevaplar = list(cevaplar)

    def generate(self, prompt):
        return self.cevaplar.pop(0)


def test_break_down_bagimlilik_ekler_ve_donguyu_yeniden_dener():
    dongulu = copy.deepcopy(TASKS)
    dongulu[2]["depends_on"] = ["backend"]            # database -> backend -> database
    llm = SiraliLLM(json.dumps({"tasks": dongulu}), json.dumps({"tasks": TASKS}))
    tasks = break_down(llm, "Kütüphane sistemi")
    assert {t["category"]: t["depends_on"] for t in tasks}["backend"] == ["database"]
    assert llm.cevaplar == []                          # ilk (döngülü) cevap reddedildi


# ---------------------------------------------------------------- dispatcher

def test_bagimli_gorev_gonderilmez_bekler():
    gonderilen = []
    routes = dispatch(gorevler(), send=lambda a, p: gonderilen.append(p["task_type"]) or True)
    assert gonderilen == ["database"]
    bekleyen = {r["task"].task_type: r["waiting_for"] for r in routes
                if r["send_status"] == "pending"}
    assert bekleyen == {"frontend": ["backend"], "backend": ["database"],
                        "testing": ["backend"]}
    assert all(r["target_agent"] for r in routes)      # ajan yine de seçildi


def test_tamamlananlar_verilirse_gonderilir():
    routes = dispatch(gorevler(), completed={"database"})
    assert {r["task"].task_type for r in routes if r["send_status"] == "sent"} == \
        {"database", "backend"}


def test_config_ile_kapatilabilir():
    routes = dispatch(gorevler(), config={"ENFORCE_TASK_DEPENDENCIES": False})
    assert all(r["send_status"] == "sent" for r in routes)


# ---------------------------------------------------------------- db_writer

def test_bagimliliklar_db_ye_yazilir(conn):
    calistir(conn)
    rows = conn.execute(
        """SELECT c.category, p.category FROM task_dependencies d
           JOIN tasks c ON c.id = d.task_id JOIN tasks p ON p.id = d.depends_on_task_id"""
    ).fetchall()
    assert sorted(rows) == [("backend", "database"), ("frontend", "backend"),
                            ("testing", "backend")]
    assert durum(conn) == {"database": "in_progress", "backend": "pending",
                           "frontend": "pending", "testing": "pending"}


def test_database_bitince_backend_hazir_olur(conn):
    req_id, ids, _ = calistir(conn)
    assert ready_tasks(conn, req_id) == []
    save_result(conn, ids["database"], None, None, "done")
    hazir = ready_tasks(conn, req_id)
    assert [h["category"] for h in hazir] == ["backend"]
    assert hazir[0]["payload"]["task_id"] == ids["backend"]


def test_basarisizlik_bagimlilara_yayilir(conn):
    _, ids, _ = calistir(conn)
    save_result(conn, ids["database"], None, None, "failed", error="SQL hatası")
    assert set(durum(conn).values()) == {"failed"}
    hata = dict(conn.execute(
        "SELECT t.category, tr.error_message FROM task_routing tr JOIN tasks t ON t.id = tr.task_id"
    ))
    assert hata["backend"].endswith("database") and hata["frontend"].endswith("backend")


def test_gonderilemeyen_gorevi_bekleyenler_basarisiz_olur(conn):
    def bozuk(agent, payload):
        raise ConnectionError("ajan kapalı")
    calistir(conn, send=bozuk)
    assert set(durum(conn).values()) == {"failed"}


def test_task_result_mesaji_kaydedilir(conn):
    _, ids, routes = calistir(conn)
    ajan = next(r["target_agent"] for r in routes if r["task"].task_type == "database")
    msg = make_task_result(ids["database"], ajan, "done", output="CREATE TABLE x(id);")
    sonuc = save_task_result(conn, msg)
    row = conn.execute(
        """SELECT r.result_status, r.output, a.agent_name FROM task_results r
           JOIN agents a ON a.id = r.agent_id WHERE r.id = ?""", (sonuc["result_id"],)
    ).fetchone()
    assert row == ("done", "CREATE TABLE x(id);", ajan)
    with pytest.raises(ProtocolError):
        save_task_result(conn, {"type": "HEARTBEAT"})


# ---------------------------------------------------------------- distribution

def test_sonuc_gelince_siradaki_gorev_gonderilir(conn):
    _, ids, _ = calistir(conn)
    gonderilen = []

    def send(agent, payload):
        gonderilen.append(payload["task_type"])
        return True

    def bitir(kategori):
        return handle_result(conn, make_task_result(ids[kategori], "x", "done"), send)

    assert [d["category"] for d in bitir("database")["dispatched"]] == ["backend"]
    # backend bitince frontend ve testing birlikte gider
    assert sorted(d["category"] for d in bitir("backend")["dispatched"]) == \
        ["frontend", "testing"]
    assert bitir("frontend")["dispatched"] == []
    assert bitir("testing")["dispatched"] == []
    assert sorted(gonderilen) == ["backend", "frontend", "testing"]
    assert set(durum(conn).values()) == {"done"}
    assert conn.execute("SELECT COUNT(*) FROM task_results").fetchone()[0] == 4


def test_bekleyen_gorev_gonderilemezse_zincir_durur(conn):
    _, ids, _ = calistir(conn)
    save_result(conn, ids["database"], None, None, "done")
    sonuc = dispatch_ready(conn, send=lambda a, p: False)
    assert [(s["category"], s["send_status"]) for s in sonuc] == [("backend", "failed")]
    assert durum(conn) == {"database": "done", "backend": "failed",
                           "frontend": "failed", "testing": "failed"}


# ---------------------------------------------------------------- context (önceki çıktılar)

def test_backend_database_semasiyla_birlikte_gonderilir(conn):
    _, ids, _ = calistir(conn)
    giden = {}

    def send(agent, payload):
        giden[payload["task_type"]] = payload
        return True

    sema = "CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT);"
    handle_result(conn, make_task_result(ids["database"], "x", "done"), send)  # dosyasız sonuç
    assert giden["backend"]["context"]["requirement"] == "Kütüphane sistemi"
    assert giden["backend"]["context"]["outputs"]["database"]["status"] == "done"

    # dosyalı sonuç: backend ajanının beklediği biçim (context["files"]["database/schema.sql"])
    _, ids2, _ = calistir(conn)
    msg = make_task_result(ids2["database"], "x", "done")
    msg["files"] = {"database/schema.sql": sema}
    handle_result(conn, msg, send)
    ctx = giden["backend"]["context"]
    assert ctx["files"] == {"database/schema.sql": sema}
    assert ctx["outputs"]["database"]["file_path"] == "database/schema.sql"


def test_frontend_ve_testing_backend_kodunu_alir(conn):
    _, ids, _ = calistir(conn)
    giden = {}

    def send(agent, payload):
        giden[payload["task_type"]] = payload
        return True

    save_result(conn, ids["database"], None, None, "done", output={"database/schema.sql": "S"})
    dispatch_ready(conn, send)
    save_result(conn, ids["backend"], None, None, "done", output={"backend/app.py": "APP"})
    dispatch_ready(conn, send)
    for kategori in ("frontend", "testing"):
        assert giden[kategori]["context"]["files"] == {"backend/app.py": "APP"}
    # gönderilen payload (context dahil) task_routing'e de yazılır
    kayit = json.loads(conn.execute(
        """SELECT tr.payload FROM task_routing tr JOIN tasks t ON t.id = tr.task_id
           WHERE t.category = 'frontend'""").fetchone()[0])
    assert kayit["context"]["files"] == {"backend/app.py": "APP"}


def test_ilk_gorevler_gereksinim_metniyle_gider():
    routes = dispatch(gorevler(), context={"requirement": "Kütüphane"})
    assert all(r["payload"]["context"] == {"requirement": "Kütüphane"} for r in routes)


def test_task_assign_context_alani():
    from shared.protocol import make_task_assign, validate_message
    msg = make_task_assign("t1", "backend", "API", "x",
                           context={"files": {"database/schema.sql": "S"}})
    assert msg["context"]["files"]["database/schema.sql"] == "S"
    assert "context" not in make_task_assign("t2", "backend", "API", "x")  # isteğe bağlı
    msg["context"] = "yanlış"
    with pytest.raises(ProtocolError):
        validate_message(msg)


def test_http_istemcisi_context_gonderir():
    from agent_client import HttpAgentClient
    from shared.protocol import make_task_ack
    giden = {}

    class Yanit:
        status_code = 202

        def json(self):
            return make_task_ack("t1", "agent_merve", accepted=True)

    def post(url, json, timeout):
        giden.update(json)
        return Yanit()

    client = HttpAgentClient({"agent_merve": "http://x:8102"}, post=post)
    client.send("agent_merve", {"task_id": "t1", "task_type": "backend", "title": "API",
                                "description": "x", "requirements": {},
                                "context": {"files": {"database/schema.sql": "S"}}})
    assert giden["context"] == {"files": {"database/schema.sql": "S"}}


def test_ayni_anda_hazir_olanlarda_backend_once_dagitilir(conn):
    """Proje 20 (kütüphane): planlı yapımda database bitince frontend ve backend birlikte hazır oldu;
    frontend (daha küçük id) önce dağıtıldı, DGX frontend'i aldı, backend Mac'teki 7B'ye kaldı."""
    from task_dependencies import parallel_with_plan
    tasks = parallel_with_plan(gorevler())
    routes = dispatch(tasks)
    req_id = save_run(conn, "Kütüphane sistemi", tasks, routes)
    ids = {r["task"].task_type: r["task"].task_id for r in routes}
    save_result(conn, ids["database"], None, None, "done")
    assert [h["category"] for h in ready_tasks(conn, req_id)] == ["backend", "frontend"]
