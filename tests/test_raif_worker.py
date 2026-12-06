"""RAIF DGX ekip üyesi (raif_worker): backend gibi büyük işleri DGX yapar; RAIF yoksa ya da
iş başarısız olursa sistem eskisi gibi akar (görev ekipteki bilgisayara gider)."""
import json
import sqlite3
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "master-agent", ROOT / "worker-agents" / "common", ROOT / "tests"):
    sys.path.insert(0, str(p))

import raif_client  # noqa: E402
import raif_worker  # noqa: E402
from team_pool import TeamPool  # noqa: E402
from test_team_pool import Clock, master, task, wait_for, worker  # noqa: E402,F401

SCORES = {"qwen2.5-coder:7b": {"coding": 79, "reasoning": 73, "context": 73}}
CONF = {**raif_client.DEFAULTS, "username": "u", "password": "p", "project_id": 12}


def real_task(task_id, category="backend"):
    t = task(task_id, category=category)
    t["context"] = {"llm": "ollama", "build_mode": "parca", "plan": {"contract": {}}}
    return t


# ---------------------------------------------------------------- havuz kuralları
def test_raif_yalnizca_backend_alir_ve_backendde_onceliklidir():
    pool = TeamPool(clock=Clock(), model_scores=SCORES)
    pool.touch("turgay", "qwen2.5-coder:7b")
    pool.touch("raif-dgx", "qwen3:30b-a3b", kinds=["backend"])   # ölçülmemiş model, yine de öncelikli
    assert pool.assign(real_task("be")) == "raif-dgx"
    assert pool.assign(real_task("fe", "frontend")) == "turgay"
    assert {m["name"]: m["kinds"] for m in pool.snapshot()["members"]} == {"raif-dgx": ["backend"], "turgay": None}


def test_sahte_llm_gorevi_dgxe_gitmez():
    pool = TeamPool(clock=Clock(), model_scores=SCORES)
    pool.touch("raif-dgx", "qwen3:30b-a3b", kinds=["backend"])
    t = task("be")
    t["context"] = {"llm": "mock"}
    assert pool.assign(t) is None   # yalnız RAIF varken sırada bekler, RAIF almaz
    payload, _ = pool.next_for("raif-dgx", busy=False)
    assert payload is None


def test_geri_birakilan_gorev_ekipteki_bilgisayara_gider():
    pool = TeamPool(clock=Clock(), model_scores=SCORES)
    pool.touch("turgay", "qwen2.5-coder:7b")
    pool.touch("raif-dgx", "qwen3:30b-a3b", kinds=["backend"])
    assert pool.assign(real_task("be")) == "raif-dgx"
    payload, _ = pool.next_for("raif-dgx", busy=False)
    assert payload["task_id"] == "be"
    assert pool.give_back("raif-dgx", "be", "RAIF'e ulaşılamadı")
    raif = pool.members["raif-dgx"]
    assert raif["running"] is None and raif["failed"] == 1
    # RAIF aynı görevi bir daha almaz (başka bilgisayar varken); bilgisayar alır
    assert pool.next_for("raif-dgx", busy=False)[0] is None
    payload, from_queue = pool.next_for("turgay", busy=False)
    assert payload["task_id"] == "be" and from_queue


# ---------------------------------------------------------------- RAIF üyesi
class Events:
    def __init__(self):
        self.items = []

    def add(self, kind, msg, **kw):
        self.items.append((kind, msg))


class StubControl:
    """ControlCenter'ın RAIF üyesinin kullandığı kısmı, gerçek bir TeamPool ile."""

    def __init__(self):
        self.pool = TeamPool(clock=Clock(), model_scores=SCORES)
        self.events = Events()
        self.results, self.given_back, self.left = [], [], []

    def pool_next(self, name, model, ip=None, platform=None, busy=None, kinds=None, prefer=None):
        m = self.pool.touch(name, model, ip=ip, platform=platform, kinds=kinds)
        payload, _ = self.pool.next_for(m["name"], busy=busy)
        return {"team_mode": True, "task": payload}

    def pool_giveback(self, name, task_id, reason=""):
        self.given_back.append((name, task_id, reason))
        return self.pool.give_back(name, task_id, reason)

    def pool_leave(self, name):
        self.left.append(name)
        self.pool.leave(name)

    def handle_result(self, message):
        self.results.append(message)
        self.pool.complete(message["agent_name"], message["task_id"], message["status"] == "done")
        return {}


def make(run_job=None, login=lambda: None):
    control = StubControl()
    w = raif_worker.RaifWorker(control, CONF, run_job=run_job, login_check=login, recheck_seconds=300,
                               threaded=False)
    return control, w


def give_backend(control, w):
    """Gerçek akıştaki gibi: RAIF ve bilgisayar ekipte, sonra backend görevi dağıtılır."""
    control.pool.touch("turgay", "qwen2.5-coder:7b")
    w.poll_once(now=0)   # RAIF ekibe katılır
    assert control.pool.assign(real_task("be")) == "raif-dgx"
    return w.poll_once(now=1)   # görevi alır ve (testte aynı akışta) çalıştırır


def test_raifa_girilemezse_ekibe_katilmaz_ve_sonra_yeniden_dener():
    calls = []

    def login():
        calls.append(1)
        raise raif_client.RaifError("RAIF'e ulaşılamadı")
    control, w = make(login=login)
    assert w.poll_once(now=0) is None and not w.available and "ulaşılamadı" in w.error
    assert "raif-dgx" not in control.pool.members   # ekipte görünmez, sistem eskisi gibi
    w.poll_once(now=100)
    assert len(calls) == 1   # 5 dk dolmadan yeniden denenmez
    w.poll_once(now=301)
    assert len(calls) == 2


def test_backend_dgxte_yapilir_sonuc_teslim_edilir():
    seen = {}

    def run_job(conf, code, stem, say, **kw):
        seen.update(code=code, stem=stem, kw=kw)
        say(f"RAIF DGX: iş 41 başladı ({conf['model']})")
        kw["info"]["job"] = 41
        return json.dumps({"status": "done", "files": {"backend/app.py": "print(1)"}, "attempts": 3,
                           "summary": "8 endpoint", "error": "", "llm_usage": {"calls": 9}})
    control, w = make(run_job=run_job)
    t = give_backend(control, w)
    assert t and t["task_id"] == "be"
    msg, = control.results
    assert msg["status"] == "done" and msg["agent_name"] == "ekip/raif-dgx"
    assert msg["files"] == {"backend/app.py": "print(1)"} and msg["model_name"] == "qwen3:30b-a3b"
    assert msg["details"]["llm_usage"] == {"calls": 9} and msg["details"]["raif_job"] == 41
    assert seen["stem"].startswith("cm_task_backend_") and "backend-agent/role.py" not in seen["code"][:200]
    assert seen["kw"]["timeout_min"] == 20 and seen["kw"]["extra_outputs"] == ()
    assert control.pool.members["raif-dgx"]["done"] == 1 and not control.given_back


def test_dgxe_ulasilamazsa_gorev_bilgisayara_gider_raif_ekipten_cikar():
    def run_job(conf, code, stem, say, info=None, **kw):
        info["error"] = "RAIF DGX kullanılamadı: RAIF'e ulaşılamadı"
        return None
    control, w = make(run_job=run_job)
    give_backend(control, w)
    assert control.given_back == [("raif-dgx", "be", "RAIF DGX kullanılamadı: RAIF'e ulaşılamadı")]
    assert not w.available and control.left == ["raif-dgx"] and not control.results
    payload, _ = control.pool.next_for("turgay", busy=False)
    assert payload["task_id"] == "be"


def test_model_gorevi_bitiremezse_gorev_bilgisayara_gider_raif_ekipte_kalir():
    def run_job(conf, code, stem, say, **kw):
        return json.dumps({"status": "failed", "files": {}, "error": "3 denemede geçerli çıktı yok"})
    control, w = make(run_job=run_job)
    give_backend(control, w)
    assert control.given_back[0][2] == "3 denemede geçerli çıktı yok"
    assert w.available and not control.left


def test_ayar_yoksa_raif_uyesi_acilmaz(master, monkeypatch, tmp_path):
    center, url, _ = master
    monkeypatch.setenv("CM_RAIF_CONFIG", str(tmp_path / "yok.json"))
    center.sync_raif_member()
    assert center.raif_worker is None


def test_ekip_modunda_raif_uyesi_acilir_sahte_yapimda_isleri_bilgisayar_yapar(master, monkeypatch, tmp_path):
    """RAIF ekipte olsa da sahte LLM yapımını ve backend dışındaki işleri bilgisayar yapar;
    yerel moda geçince RAIF üyesi kapanır."""
    center, url, db_path = master
    f = tmp_path / "raif_local.json"
    f.write_text(json.dumps({"username": "u", "password": "p", "project_id": 12}), encoding="utf-8")
    monkeypatch.setenv("CM_RAIF_CONFIG", str(f))
    monkeypatch.setattr(raif_worker.RaifWorker, "_login", lambda self: None)
    monkeypatch.setattr(raif_worker, "POLL_SECONDS", 0.1)
    center.sync_raif_member()
    w = center.raif_worker
    assert w is not None and w.kinds == ["backend", "frontend", "testing", "database"] and w.prefer == ["backend"]
    w.poll_seconds = 0.1
    pc = worker(url, "turgay", "qwen2.5-coder:7b")
    pc.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 2)
        r = requests.post(f"{url}/api/run", json={"requirement": "Basit bir not uygulaması",
                                                  "llm": "mock"}, timeout=30)
        req_id = r.json()["requirement_id"]

        def all_done():
            with sqlite3.connect(db_path) as conn:
                rows = conn.execute("SELECT status FROM tasks WHERE requirement_id = ?", (req_id,)).fetchall()
            return rows and all(s == "done" for (s,) in rows)
        assert wait_for(all_done, 30)
        members = {m["name"]: m for m in center.pool.snapshot()["members"]}
        assert members["raif-dgx"]["done"] == 0 and members["raif-dgx"]["prefer"] == ["backend"]
        assert members["raif-dgx"]["platform"] == "RAIF DGX Spark"
    finally:
        pc.stop()
    center.set_network("local")
    assert center.raif_worker is None


def test_planli_yapimda_frontend_backendi_beklemez():
    """Yapım 12: backend DGX'teyken bilgisayar 1:36 boş bekledi. Plan varken frontend yalnızca
    database'i bekler; backend ve frontend aynı anda çalışır. Testing ve integration aynı kalır."""
    from task_dependencies import CATEGORY_DEPENDENCIES, add_dependencies, parallel_with_plan
    tasks = add_dependencies([{"category": c} for c in ("database", "backend", "frontend", "testing")] +
                             [{"category": "integration"}])
    assert {t["category"]: t["depends_on"] for t in tasks}["frontend"] == ["backend"]   # tek seferde
    deps = {t["category"]: t["depends_on"] for t in parallel_with_plan(tasks)}
    assert deps["frontend"] == ["database"] and deps["backend"] == ["database"]
    assert deps["testing"] == ["backend"] and set(deps["integration"]) >= {"frontend", "backend"}
    assert CATEGORY_DEPENDENCIES["frontend"] == ["backend"]


def test_dgx_backend_onceligini_korur_bosta_kalinca_diger_isleri_de_alir():
    """Yapım 16: DGX backend'i bitirip boşta kaldı, testing'i Mac yaptı. Artık DGX boştaysa
    frontend/testing de alır; ama sırada backend varken onu başka türe kaptırmaz."""
    import team_pool
    pool = team_pool.TeamPool(model_scores={"qwen3:30b-a3b": {"coding": 90, "reasoning": 90, "context": 90},
                                            "qwen2.5-coder:7b": {"coding": 79, "reasoning": 73, "context": 73}})
    pool.touch("raif-dgx", "qwen3:30b-a3b", kinds=["backend", "frontend", "testing"], prefer=["backend"])
    pool.touch("mac", "qwen2.5-coder:7b")

    def task(tid, cat):
        return {"task_id": tid, "category": cat, "title": cat, "context": {}}
    # backend sırada beklerken DGX frontend'i almaz (Mac alır); backend DGX'e gider
    pool.waiting.append(task("be", "backend"))
    assert pool.pick(task("fe", "frontend")) == "mac"
    pool.waiting.clear()
    assert pool.pick(task("be", "backend")) == "raif-dgx"
    # sırada backend yokken DGX (daha iyi model) testing'i alır
    assert pool.pick(task("te", "testing")) == "raif-dgx"
    # yalnızca kinds verilmiş eski ayar: hepsi öncelikli sayılır
    pool.touch("raif-dgx", "qwen3:30b-a3b", kinds=["backend"])
    assert pool.members["raif-dgx"]["prefer"] == ["backend"]


def test_bir_turu_hic_yapmamis_uye_o_turde_bir_kez_denenir():
    """Yapım 17: DGX testing yapmamıştı; backend/database süreleri sayıldı, testing Mac'e gitti."""
    import team_pool
    pool = team_pool.TeamPool(model_scores={"qwen3:30b-a3b": {"coding": 79, "reasoning": 80, "context": 80},
                                            "qwen2.5-coder:7b": {"coding": 79, "reasoning": 73, "context": 73}})
    pool.touch("raif-dgx", "qwen3:30b-a3b", kinds=["backend", "testing"], prefer=["backend"])
    pool.touch("mac", "qwen2.5-coder:7b")
    pool.members["raif-dgx"]["times"] = {"backend": [120.0], "database": [60.0]}
    pool.members["mac"]["times"] = {"testing": [40.0]}
    task = {"task_id": "te", "category": "testing", "title": "Tests", "context": {},
            "weights": {"coding": 1, "reasoning": 0, "context": 0}}
    assert pool.pick(task) == "raif-dgx"
    pool.members["raif-dgx"]["times"]["testing"] = [90.0]   # artık ölçüldü: hızlı olan seçilir
    assert pool.pick(task) == "mac"

