"""Ekip modu: ekip arkadaşları kendi panellerinden "Ekibe katıl" ile bilgisayarlarını ekler,
Master görevleri o an boşta olan ve modeli göreve en uygun bilgisayara verir."""
import json
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest
import requests

import control_center
from control_center import ControlCenter
from team_pool import TeamPool, clean_name, is_pool_agent, load_model_scores

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(DB_DIR))
sys.path.insert(0, str(ROOT / "requirements-service"))
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
from seed_agents import seed_agents  # noqa: E402
import server as panel  # noqa: E402
import pool_worker  # noqa: E402
from pool_worker import PoolAgent, PoolWorker  # noqa: E402
from shared import protocol  # noqa: E402

SCORES = {"iyi-model": {"coding": 90, "reasoning": 80, "context": 70},
          "zayif-model": {"coding": 40, "reasoning": 40, "context": 40}}


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def task(task_id, weights=None, category="backend"):
    return {"task_id": task_id, "title": task_id, "category": category,
            "weights": weights or {"coding": 1, "reasoning": 0, "context": 0}}


# ---------------------------------------------------------------- TeamPool
def test_isim_temizleme_ve_havuz_ajani():
    assert clean_name("Esra's PC") == "esra-s-pc"
    assert clean_name("  LAPTOP-9R1NMJ0P ") == "laptop-9r1nmj0p"
    assert is_pool_agent("ekip") and is_pool_agent("ekip/esra")
    assert not is_pool_agent("agent_esra") and not is_pool_agent(None)


def test_model_olcumleri_okunur():
    scores = load_model_scores()
    assert scores, "Sprint 2 ölçümleri okunamadı"
    for s in scores.values():
        assert set(s) == {"coding", "reasoning", "context"}


def test_bosta_ve_en_uygun_bilgisayar_secilir():
    events = []
    pool = TeamPool(on_event=lambda *a, **k: events.append(a), model_scores=SCORES)
    pool.touch("esra", "zayif-model", ip="100.108.87.80")
    pool.touch("merve", "iyi-model")
    assert [e[1] for e in events][0].startswith("Ekibe katıldı: esra")
    assert pool.assign(task("T1")) == "merve"           # modeli daha iyi
    assert pool.assign(task("T2")) == "esra"            # merve'nin elinde iş var
    assert pool.assign(task("T3")) is None              # herkes meşgul → sıra
    assert pool.snapshot()["waiting"] == 1
    assert pool.next_for("merve") == (task("T1"), False)
    pool.complete("ekip/merve", "T1", ok=True)
    assert pool.next_for("merve", busy=True) == (None, False)  # önceki işi henüz kapatmadı
    assert pool.next_for("merve", busy=False) == (task("T3"), True)  # sıradaki görev ilk boşalana
    snap = {m["name"]: m for m in pool.snapshot()["members"]}
    assert snap["merve"]["done"] == 1 and snap["merve"]["status"] == "busy"
    assert snap["esra"]["ip"] == "100.108.87.80"


def test_sessiz_kalan_bilgisayar_secilmez_ve_ayrilinca_gorev_doner():
    clock = Clock()
    pool = TeamPool(model_scores=SCORES, offline_after=15, clock=clock)
    pool.touch("esra", "iyi-model")
    pool.touch("okan", "zayif-model")
    clock.t += 20
    pool.touch("okan", "zayif-model")
    assert pool.assign(task("T1")) == "okan"            # esra 20 sn'dir sormadı
    assert {m["name"]: m["status"] for m in pool.snapshot()["members"]}["esra"] == "offline"
    pool.leave("okan")                                  # henüz almadığı görev sıraya döner
    assert pool.snapshot()["waiting"] == 1 and not pool.has_active()


def test_baglantisi_kopanin_gorevi_baskasina_verilir():
    clock, events = Clock(), []
    pool = TeamPool(on_event=lambda *a, **k: events.append(a), model_scores=SCORES,
                    offline_after=15, clock=clock)
    pool.touch("esra", "iyi-model")
    pool.touch("okan", "zayif-model")
    assert pool.assign(task("T1")) == "esra"
    pool.next_for("esra")                         # esra görevi aldı ...
    clock.t += 10
    pool.next_for("okan")
    clock.t += 10                                 # ... sonra 20 sn sessiz kaldı
    assert pool.next_for("okan") == (task("T1"), True)
    assert any("bağlantısı koptu" in e[1] for e in events)
    assert {m["name"]: m["current_task"] for m in pool.snapshot()["members"]}["esra"] is None


def test_sonucu_ulasmayan_bilgisayar_bosa_alinir():
    events = []
    pool = TeamPool(on_event=lambda *a, **k: events.append(a), model_scores=SCORES)
    pool.touch("esra", "iyi-model")
    pool.assign(task("T1"))
    pool.next_for("esra")
    assert pool.next_for("esra", busy=True) == (None, False)   # çalışıyor
    pool.assign(task("T2"))                                     # sıraya girer
    assert pool.next_for("esra", busy=False) == (task("T2"), True)
    assert any("ulaşmadı" in e[1] for e in events)
    assert pool.snapshot()["members"][0]["failed"] == 1


def test_gecersiz_katilim():
    pool = TeamPool(model_scores=SCORES)
    with pytest.raises(ValueError):
        pool.touch("", "iyi-model")
    with pytest.raises(ValueError):
        pool.touch("esra", "")


def test_havuz_ajani_her_kategoriyi_alir_tek_seferde_bir_gorev():
    agent = PoolAgent("ekip/esra", model_name="m")
    msg = lambda tid, cat: protocol.make_task_assign(task_id=tid, category=cat, title=tid,
                                                    description=tid, weights={})
    assert agent.receive_task(msg("T1", "database"))["accepted"]
    assert agent.category == "database"
    assert not agent.receive_task(msg("T2", "frontend"))["accepted"]
    agent.finish_task("T1")
    assert agent.receive_task(msg("T2", "frontend"))["accepted"]
    assert agent.category == "frontend"


# ---------------------------------------------------------------- uçtan uca
@pytest.fixture
def master(tmp_path, monkeypatch):
    db_path = tmp_path / "agents.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
    monkeypatch.setattr(control_center, "detect_tailscale_ip", lambda: None)
    center = ControlCenter(db_path, master_url="http://127.0.0.1:8000", network="local",
                           projects_dir=tmp_path / "projects", poll_interval=0.2)
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=center)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    center.master_url = url
    center.set_network("team")
    center.start_polling()
    yield center, url, db_path
    srv.shutdown()
    srv.server_close()
    center.shutdown()


def worker(url, name, model):
    w = PoolWorker(url, name, model, poll_interval=0.1, llm_factory=lambda m: None)
    w.runner.mock_delay = 0.2
    return w


def wait_for(cond, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def test_ekip_modu_degilken_soru_reddedilmez_ama_gorev_yok(master):
    center, url, _ = master
    center.set_network("local")
    r = requests.post(f"{url}/api/pool/next", json={"name": "esra", "model": "m"}, timeout=5)
    assert r.status_code == 200 and r.json()["team_mode"] is False and r.json()["task"] is None


def test_ekipte_kimse_yokken_calistirma_aciklamali_hata(master):
    _, url, _ = master
    r = requests.post(f"{url}/api/run", json={"requirement": "Basit bir yapılacaklar listesi API'si",
                                              "llm": "mock"}, timeout=10)
    assert r.status_code == 409 and "Ekibe katıl" in r.json()["error"]


def test_iki_bilgisayarla_uctan_uca(master):
    center, url, db_path = master
    workers = [worker(url, "Esra", "qwen2.5-coder:7b"), worker(url, "merve", "gemma3:4b")]
    for w in workers:
        w.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 2)
        assert all(w.connected and w.team_mode for w in workers)
        info = requests.get(f"{url}/api/system", timeout=5).json()["network"]
        assert info["mode"] == "team" and "team" in info["modes"]
        assert {m["name"] for m in info["pool"]["members"]} == {"esra", "merve"}

        r = requests.post(f"{url}/api/run", json={
            "requirement": "Kullanıcıların not ekleyip silebildiği basit bir not uygulaması",
            "llm": "mock"}, timeout=30)
        assert r.status_code == 200, r.text
        req_id = r.json()["requirement_id"]

        def all_done():
            with sqlite3.connect(db_path) as conn:
                rows = conn.execute("SELECT status FROM tasks WHERE requirement_id = ?",
                                    (req_id,)).fetchall()
            return rows and all(s == "done" for (s,) in rows)
        assert wait_for(all_done, 30), center.events.since(0)[-10:]

        with sqlite3.connect(db_path) as conn:
            agents = {a for (a,) in conn.execute(
                """SELECT DISTINCT a.agent_name FROM task_routing tr
                   JOIN tasks t ON t.id = tr.task_id JOIN agents a ON a.id = tr.agent_id
                   WHERE t.requirement_id = ?""", (req_id,))}
        assert agents <= {"ekip/esra", "ekip/merve"} and agents, agents
        snap = center.pool.snapshot()
        assert sum(m["done"] for m in snap["members"]) >= 4 and snap["waiting"] == 0

        # Ajan kartlarında sanal "ekip" ajanı ve katılanlar gösterilmez
        names = [a["agent_name"] for a in requests.get(f"{url}/api/agents", timeout=5).json()]
        assert not any(is_pool_agent(n) for n in names)
        # Görev listesinde görevi yapan bilgisayar görünür
        tasks = requests.get(f"{url}/api/tasks", timeout=5).json()
        assert {t["assigned_agent"] for t in tasks} <= {"ekip/esra", "ekip/merve"}
    finally:
        for w in workers:
            w.stop()
    assert wait_for(lambda: center.pool.snapshot()["active"] == 0, 5)


def test_bu_bilgisayari_ekibe_katma_yalnizca_yerelden(master, monkeypatch):
    center, url, _ = master
    monkeypatch.setattr(pool_worker, "join_defaults", lambda port=8000, **kw: {
        "device_name": "turgay-macbook-air", "ip": "100.76.63.71", "models": ["gemma3:4b"],
        "default_master": url, "ollama_ok": True, "platform": "Darwin"})
    st = requests.get(f"{url}/api/pool/local", timeout=5).json()
    assert st["active"] is False and st["models"] == ["gemma3:4b"]
    r = requests.post(f"{url}/api/pool/local/start", json={"master_url": "kotu-adres", "name": "x",
                                                           "model": "m"}, timeout=5)
    assert r.status_code == 400
    r = requests.post(f"{url}/api/pool/local/start", headers={"Origin": "https://evil.example"},
                      json={"master_url": url, "name": "x", "model": "m"}, timeout=5)
    assert r.status_code == 403
    r = requests.post(f"{url}/api/pool/local/start", json={
        "master_url": url, "name": "turgay-macbook-air", "model": "gemma3:4b"}, timeout=5)
    assert r.status_code == 200 and r.json()["active"] is True
    assert wait_for(lambda: center.pool.has_active())     # kendi Master'ına da katılabilir
    assert requests.get(f"{url}/api/pool/local", timeout=5).json()["connected"] is True
    r = requests.post(f"{url}/api/pool/local/stop", json={}, timeout=5)
    assert r.json()["active"] is False
    assert wait_for(lambda: not center.pool.has_active(), 5)


def test_ulasilamayan_master_anlasilir_hata():
    w = PoolWorker("http://127.0.0.1:9", "esra", "m", llm_factory=lambda m: None)
    assert w.poll_once() is None
    assert not w.connected and "ekip modunda" in w.error


def test_ollama_adresi_ortam_degiskeninden():
    from shared.config import _ollama_url
    assert _ollama_url("") == "http://127.0.0.1:11434"
    assert _ollama_url("http://192.168.176.1:11434") == "http://192.168.176.1:11434"
    assert _ollama_url("192.168.176.1") == "http://192.168.176.1:11434"
    assert _ollama_url("0.0.0.0") == "http://127.0.0.1:11434"
    assert _ollama_url("0.0.0.0:11500/") == "http://127.0.0.1:11500"


def test_wslde_windows_ollamasi_bulunur(monkeypatch):
    import join
    monkeypatch.setattr(join, "is_wsl", lambda: True)
    monkeypatch.setattr(join, "wsl_windows_host", lambda: "192.168.176.1")
    seen = []
    def models(url):
        seen.append(url)
        return ["qwen2.5-coder:7b"] if "192.168.176.1" in url else None
    monkeypatch.setattr(pool_worker, "ollama_models", models)
    assert pool_worker.find_ollama() == ("http://192.168.176.1:11434", ["qwen2.5-coder:7b"])
    assert seen[0] == pool_worker.config.OLLAMA_HOST  # önce bu bilgisayar denenir
    w = PoolWorker("http://127.0.0.1:9", "esra", "m", ollama_url="http://192.168.176.1:11434")
    assert w.status()["ollama_url"] == "http://192.168.176.1:11434"


def test_ayni_ad_iki_bilgisayarda_kullanilamaz():
    pool = TeamPool(model_scores=SCORES)
    pool.touch("laptop", "iyi-model", ip="100.1.1.1")
    pool.touch("laptop", "iyi-model", ip="100.1.1.1")          # aynı bilgisayar: sorun yok
    with pytest.raises(ValueError, match="başka bir bilgisayarda"):
        pool.touch("laptop", "zayif-model", ip="100.2.2.2")
    assert len(pool.snapshot()["members"]) == 1


def test_ad_cakismasi_kartta_gorunur(master):
    _, url, _ = master
    a = PoolWorker(url, "laptop", "m", llm_factory=lambda m: None)
    b = PoolWorker(url, "laptop", "m", llm_factory=lambda m: None)
    a.ip, b.ip = "100.1.1.1", "100.2.2.2"
    a.poll_once()
    assert a.connected
    assert b.poll_once() is None and not b.connected and "farklı bir ad" in b.error


def test_ekipte_gecici_hata_yeniden_denenir_ve_baska_bilgisayar_alabilir(master):
    """S4-05 + ekip modu: Ollama'ya ulaşamayan bilgisayarın görevi (geçici hata) havuza
    yeniden gönderilir; o an boşta olan bilgisayar alır ve zincir tamamlanır."""
    from types import SimpleNamespace
    center, url, db_path = master
    center.retry_backoff = 0.1
    calls = {"backend": 0}

    def rol(category):
        def run(t, ctx, llm):
            if category == "backend":
                calls["backend"] += 1
                if calls["backend"] == 1:
                    return {"status": "failed", "error": "Ollama'ya bağlanılamadı (connection refused)"}
            return {"status": "done", "files": {f"{category}/x.txt": "ok"}}
        return SimpleNamespace(run=run)

    workers = [worker(url, "esra", "qwen2.5-coder:7b"), worker(url, "merve", "gemma3:4b")]
    for w in workers:
        w.runner.role_loader = rol
        w.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 2)
        info = center.run("Basit bir not uygulaması", mode="ollama_yok")
        req_id = info["requirement_id"]

        def statuses():
            with sqlite3.connect(db_path) as conn:
                return dict(conn.execute("SELECT category, status FROM tasks WHERE requirement_id = ?",
                                         (req_id,)).fetchall())
        assert wait_for(lambda: set(statuses().values()) == {"done"}, 40), statuses()
        assert calls["backend"] == 2
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                """SELECT tr.dispatch_status, tr.failure_type, a.agent_name FROM task_routing tr
                   JOIN tasks t ON t.id = tr.task_id JOIN agents a ON a.id = tr.agent_id
                   WHERE t.requirement_id = ? AND t.category = 'backend' ORDER BY tr.id""",
                (req_id,)).fetchall()
        assert len(rows) == 2 and rows[0][:2] == ("failed", "llm_unreachable")
        assert all(r[2].startswith("ekip/") for r in rows)   # sanal "ekip" değil, gerçek bilgisayar
    finally:
        for w in workers:
            w.stop()


def test_ekipte_kod_incelemesi_ve_geri_gonderme(master):
    """S4-04 + ekip modu: incelemeler de havuza gider; ciddi sorun bulunan görev yorumlarla
    yeniden havuza gider, düzeltilip tekrar incelenir ve yapım tamamlanır."""
    from types import SimpleNamespace
    center, url, db_path = master
    seen = {"backend": 0, "reviews": 0, "feedback": None}

    def rol(category):
        def run(t, ctx, llm):
            if category == "review":
                seen["reviews"] += 1
                bad = ("backend/app.py" in str(t) + str(ctx)) and seen["backend"] == 1
                if bad:
                    return {"status": "done", "summary": "1 ciddi sorun",
                            "files": {"review/backend.md": "# SQL injection"},
                            # rolün ek alanları TASK_RESULT.details'e gider
                            "verdict": "changes_requested", "serious": 1,
                            "feedback": "backend/app.py:3 SQL injection: ? kullanın"}
                return {"status": "done", "summary": "Onaylandı",
                        "files": {"review/x.md": "ok"}, "verdict": "approved", "serious": 0}
            if category == "backend":
                seen["backend"] += 1
                if seen["backend"] == 2:
                    seen["feedback"] = t.get("description", "")
            return {"status": "done", "files": {f"{category}/app.py" if category == "backend"
                                                else f"{category}/x.txt": "ok"}}
        return SimpleNamespace(run=run)

    workers = [worker(url, "esra", "qwen2.5-coder:7b"), worker(url, "melisa", "qwen2.5-coder:7b")]
    for w in workers:
        w.runner.role_loader = rol
        w.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 2)
        req_id = center.run("Basit bir not uygulaması", mode="ollama_yok")["requirement_id"]

        def statuses():
            with sqlite3.connect(db_path) as conn:
                return dict(conn.execute("SELECT category, status FROM tasks WHERE requirement_id = ?",
                                         (req_id,)).fetchall())
        assert wait_for(lambda: set(statuses().values()) == {"done"}, 60), statuses()
        assert seen["backend"] == 2 and "SQL injection" in (seen["feedback"] or "")
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                """SELECT t.category, r.status, r.agent_name FROM code_reviews r
                   JOIN tasks t ON t.id = r.task_id WHERE t.requirement_id = ? ORDER BY r.id""",
                (req_id,)).fetchall()
        backend = [r[1] for r in rows if r[0] == "backend"]
        assert backend == ["changes_requested", "approved"], rows
        assert {r[0] for r in rows} == {"database", "backend", "frontend", "testing"}
        assert all(r[2].startswith("ekip/") for r in rows), rows   # incelemeyi yapan bilgisayar
        assert not center._unsynced                                # takılı kalan atama yok
        # 5 görev + 1 düzeltme + 5 inceleme (4 + backend tekrar)
        assert sum(m["done"] for m in center.pool.snapshot()["members"]) == 5 + 1 + 5
    finally:
        for w in workers:
            w.stop()


def test_ekipte_cakisma_cozumu(master):
    """S4-07 + ekip modu: Integration uyumsuzluk bulur; sorumlu görev (frontend) havuz
    üzerinden yeniden yapılır, Integration tekrar çalışır ve çakışma 'resolved' olur."""
    from types import SimpleNamespace
    center, url, db_path = master
    seen = {"frontend": 0, "integration": 0, "revision": ""}
    problem = "frontend GET /api/authors çağırıyor, backend'de böyle bir endpoint yok"

    def rol(category):
        def run(t, ctx, llm):
            if category == "review":
                return {"status": "done", "summary": "Onaylandı", "files": {"review/x.md": "ok"},
                        "verdict": "approved", "serious": 0}
            if category == "integration":
                seen["integration"] += 1
                if seen["integration"] == 1:
                    return {"status": "failed", "error": problem,
                            "files": {"integration/report.md": "# Integration\n" + problem},
                            "checks": [{"key": "endpoints", "status": "fail", "problems": [problem]}]}
                return {"status": "done", "files": {"integration/report.md": "# Integration\nok"},
                        "checks": [{"key": "endpoints", "status": "pass", "problems": []}]}
            if category == "frontend":
                seen["frontend"] += 1
                if seen["frontend"] == 2:
                    seen["revision"] = t.get("description", "")
                    seen["previous_agent"] = (ctx or {}).get("previous_agent")
                    seen["revision_files"] = (ctx or {}).get("revision_files")
            return {"status": "done", "files": {f"{category}/x.txt": "ok"}}
        return SimpleNamespace(run=run)

    workers = [worker(url, "esra", "qwen2.5-coder:7b"), worker(url, "okan", "gemma3:4b")]
    for w in workers:
        w.runner.role_loader = rol
        w.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 2)
        req_id = center.run("Basit bir kütüphane uygulaması", mode="ollama_yok")["requirement_id"]

        def finished():
            with sqlite3.connect(db_path) as conn:
                rows = dict(conn.execute("SELECT category, status FROM tasks WHERE requirement_id = ?",
                                         (req_id,)).fetchall())
                try:  # tablo ilk çakışmada oluşturulur
                    resolved = conn.execute(
                        "SELECT COUNT(*) FROM conflicts WHERE status = 'resolved'").fetchone()[0]
                except sqlite3.OperationalError:
                    resolved = 0
            # çakışma kaydı, görevler 'done' olduktan hemen sonra güncellenir: onu da bekle
            return seen["integration"] >= 2 and set(rows.values()) == {"done"} and resolved
        assert wait_for(finished, 60), seen
        assert seen["frontend"] == 2 and "S4-07 REVISION" in seen["revision"] and problem in seen["revision"]
        # düzeltme, ilk kodu yazan bilgisayarı ve önceki dosyayı bilir (context'te kaybolmaz)
        assert str(seen.get("previous_agent") or "").startswith("ekip/"), seen
        assert seen.get("revision_files") == {"frontend/x.txt": "ok"}, seen
        with sqlite3.connect(db_path) as conn:
            conflicts = conn.execute("SELECT category, status FROM conflicts WHERE requirement_id = ?",
                                     (req_id,)).fetchall()
            agents = {a for (a,) in conn.execute(
                """SELECT a.agent_name FROM task_routing tr JOIN tasks t ON t.id = tr.task_id
                   JOIN agents a ON a.id = tr.agent_id WHERE t.requirement_id = ?""", (req_id,))}
        assert conflicts == [("frontend", "resolved")], conflicts
        assert agents and all(a.startswith("ekip/") for a in agents), agents  # 'ekip'te takılı yok
        assert not center._unsynced
    finally:
        for w in workers:
            w.stop()


def test_macte_tailscale_ip_arayuzden_bulunur(monkeypatch):
    """macOS'taki Tailscale uygulamasında UDP yolu Wi-Fi adresini verir; IP ağ
    arayüzlerinden (ifconfig) bulunur. Bulunamazsa ekip arkadaşları panele ulaşamazdı."""
    import subprocess
    monkeypatch.setattr(control_center, "_udp_tailscale_ip", lambda: None)
    control_center._ts_cache.update(at=0.0, ip=None)
    ifconfig = ("en0: flags=8863<UP,BROADCAST> mtu 1500\n\tinet 192.168.1.34 netmask 0xffffff00\n"
                "utun4: flags=8051<UP,POINTOPOINT> mtu 1280\n"
                "\tinet 100.76.63.71 --> 100.76.63.71 netmask 0xffffffff\n")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        return subprocess.CompletedProcess(cmd, 0, stdout=ifconfig if cmd[0] == "ifconfig" else "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert control_center.detect_tailscale_ip() == "100.76.63.71"
    assert control_center.detect_tailscale_ip() == "100.76.63.71"
    assert calls == ["ifconfig"]                         # 30 sn saklanır
    control_center._ts_cache.update(at=0.0, ip=None)


def test_olcum_adi_ile_ollama_adi_eslesir():
    """Ölçüm dosyasında "qwen3.5:4b (no-think)", Ollama'da "qwen3.5:4b": aynı model sayılır
    (ajanlar da düşünme kapalı çalıştırır). Önce eşleşmediği için ortalama 60 görünüyordu."""
    pool = TeamPool(model_scores={"qwen3.5:4b (no-think)": {"coding": 57, "reasoning": 83, "context": 80},
                                  "llama3.2:3b": {"coding": 50, "reasoning": 50, "context": 50}})
    assert pool.skills_for("qwen3.5:4b") == {"coding": 57, "reasoning": 83, "context": 80}
    assert pool.skills_for("qwen3.5:4b (no-think)")["reasoning"] == 83
    assert pool.skills_for("llama3.2:3b")["coding"] == 50
    assert pool.skills_for("qwen3.5:9b")["coding"] == 60          # başka boyut: ölçülmedi
    pool.touch("mahmut", "qwen3.5:4b")
    m = pool.snapshot()["members"][0]
    assert m["measured"] and m["skills"]["reasoning"] == 83
    pool.touch("okan", "mistral:7b")
    assert not {x["name"]: x for x in pool.snapshot()["members"]}["okan"]["measured"]


def test_ajanlar_dusunme_modunu_kapatir_desteklemeyen_model_yine_calisir(monkeypatch):
    import task_runner
    import llm_client
    sent = []

    class R:
        def __init__(self, code, body): self.status_code, self.text, self._b = code, body, body
        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(self.text)
        def json(self): return {"response": "ok"}

    def post(url, json=None, timeout=None):
        sent.append(dict(json))
        if "think" in json and json["model"].startswith("gemma"):
            return R(400, '{"error":"\\"gemma3:4b\\" does not support thinking"}')
        return R(200, "")
    monkeypatch.setattr(llm_client.requests, "post", post)
    factory = task_runner.ollama_llm_factory("http://127.0.0.1:11434")
    assert factory("qwen3.5:4b").generate("x", json_mode=False) == "ok"
    assert sent[-1]["think"] is False                               # düşünme kapalı
    gemma = factory("gemma3:4b")
    assert gemma.generate("x", json_mode=False) == "ok"             # alansız tekrar denendi
    assert "think" not in sent[-1]
    gemma.generate("y", json_mode=False)
    assert "think" not in sent[-1] and len(sent) == 4               # bir daha gönderilmedi


def test_inceleme_raporu_gereksinim_metnini_ezmez(tmp_path):
    """S4-04'te rapor 'text' değişkenine okunuyordu; panelin başlığında gereksinim yerine
    '# Kod incelemesi: database **Sonuç:** ...' görünüyordu (yalnızca gerçek modelle)."""
    from progress import requirement_progress
    db_path = tmp_path / "agents.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
        conn.execute("INSERT INTO requirements (requirement_text) VALUES ('bir market uygulaması')")
        conn.execute("""INSERT INTO tasks (task_id, requirement_id, category, title, description, status)
                        VALUES ('t1', 1, 'database', 'Şema', 'x', 'done')""")
        conn.execute("""INSERT INTO code_reviews (review_id, task_id, round, status, report)
                        VALUES ('r1', 1, 1, 'approved', '# Kod incelemesi: database\n**Sonuç:** ✅')""")
        p = requirement_progress(conn, 1)
    assert p["requirement"]["text"] == "bir market uygulaması"
    assert any(f["path"] == "review/database.md" for f in p["steps"][0]["files"])


def test_ekibi_ekip_secen_kurar_acik_ekipler_bulunur(master):
    """Master, sağ üstten 'Ekip'i seçen kişidir. 'Ekibe katıl' kartı ağdaki açık ekipleri
    GET /api/pool/info ile bulur; ekip modunda olmayan panel listeye girmez."""
    center, url, db_path = master                       # bu panel ekip modunda
    host, port = url.replace("http://", "").split(":")
    port = int(port)
    info = requests.get(f"{url}/api/pool/info", timeout=5).json()
    assert info["team_mode"] is True and info["active"] == 0
    worker(url, "esra", "m").poll_once()                # ekibe bir bilgisayar katıldı
    found = pool_worker.find_masters(own_ip=None, port=port, peers=[host, "127.0.0.9"])  # .9: kimse yok
    assert [m["url"] for m in found] == [url] and found[0]["members"] == 1
    assert pool_worker.find_masters(own_ip=host, peers=[host], port=port) == []   # kendini yoklamaz
    center.set_network("local")                         # Ekip'ten çıkan panel Master değildir
    assert pool_worker.find_masters(peers=[host], port=port) == []
    assert requests.get(f"{url}/api/pool/info", timeout=5).json()["team_mode"] is False


def test_katilma_karti_varsayilan_master(monkeypatch):
    monkeypatch.setattr(pool_worker, "local_tailscale_ip", lambda: "100.104.232.0")
    monkeypatch.setattr(pool_worker, "find_ollama", lambda: ("http://127.0.0.1:11434", ["qwen3.5:4b"]))
    pakim = {"url": "http://100.104.232.0:8000", "ip": "100.104.232.0", "name": "macbookpro",
             "members": 2, "waiting": 0}
    monkeypatch.setattr(pool_worker, "find_masters", lambda own_ip=None, **kw: [pakim])
    d = pool_worker.join_defaults(8000)
    assert d["default_master"] == pakim["url"] and d["masters"] == [pakim]
    d = pool_worker.join_defaults(8000, team_mode_here=True)       # Master bu bilgisayar
    assert d["default_master"] == "http://127.0.0.1:8000" and d["team_mode_here"]
    monkeypatch.setattr(pool_worker, "find_masters", lambda own_ip=None, **kw: [])
    assert pool_worker.join_defaults(8000)["default_master"].endswith(":8000")   # config yedeği


def test_ayni_kalitede_hizli_bilgisayar_secilir():
    """Kütüphane denemesi: her backend işi qwen2.5-coder (79) olan Esra'ya gitti, her deneme
    2-4 dk; gemma3 (76) olan hızlı bilgisayarlar boşta bekledi. 5 puan içi aynı kalite sayılır."""
    clock = Clock()
    scores = {"qwen2.5-coder:7b": {"coding": 79, "reasoning": 73, "context": 73},
              "gemma3:4b": {"coding": 76, "reasoning": 73, "context": 73},
              "qwen3.5:4b": {"coding": 57, "reasoning": 83, "context": 80}}
    pool = TeamPool(model_scores=scores, clock=clock)
    for name, model in (("esra", "qwen2.5-coder:7b"), ("merve", "gemma3:4b"), ("pakim", "qwen3.5:4b")):
        pool.touch(name, model)
    backend = lambda tid: {"task_id": tid, "title": tid, "category": "backend",
                           "weights": {"coding": 1, "reasoning": 0, "context": 0}}

    def alive():                  # bilgisayarlar birkaç saniyede bir soruyor
        for m in list(pool.members.values()):
            pool.touch(m["name"], m["model"])

    def run(name, tid, seconds):
        alive()
        assert pool.assign(backend(tid)) == name
        pool.next_for(name)
        clock.t += seconds
        pool.complete("ekip/" + name, tid, ok=True)
    run("esra", "B1", 240)        # süresi bilinmeyenler bir kez denenir: önce en iyi puan
    run("merve", "B2", 60)        # merve'nin süresi henüz bilinmiyordu
    run("merve", "B3", 60)        # artık hızlı olan seçilir (79 ile 76 aynı kalite)
    alive()
    assert pool.assign(backend("B4")) == "merve"
    snap = {m["name"]: m for m in pool.snapshot()["members"]}
    assert snap["esra"]["avg_seconds"] == 240 and snap["merve"]["avg_seconds"] == 60
    # kalite farkı büyükse hız önemsizdir: pakim (57) backend almaz
    pool.next_for("merve")
    assert pool.assign(backend("B5")) == "esra"


def test_tek_bilgisayarda_eksik_model_yuklu_modele_duser(tmp_path, monkeypatch):
    db_path = tmp_path / "agents.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
    center = ControlCenter(db_path, network="local", projects_dir=tmp_path / "p")
    try:
        center._models_cache = (time.monotonic(), ["qwen2.5-coder:7b", "qwen3.5:4b"])
        assert center._usable_model("gemma3:4b", "agent_merve") == "qwen2.5-coder:7b"
        assert any("gemma3:4b bu bilgisayarda yüklü değil" in e["message"] for e in center.events.since(0))
        assert center._usable_model("qwen3.5:4b (no-think)", "Master") == "qwen3.5:4b"
        center._models_cache = (time.monotonic(), ["llama3.2:latest"])
        assert center._usable_model("llama3.2", "x") == "llama3.2:latest"
        center._models_cache = (time.monotonic(), None)                  # Ollama kapalı
        assert center._usable_model("gemma3:4b", "x") == "gemma3:4b"
        center.model_override = "qwen3.5:4b"
        center._models_cache = (time.monotonic(), ["qwen3.5:4b", "qwen2.5-coder:7b"])
        assert center._usable_model("gemma3:4b", "x") == "qwen3.5:4b"   # --model tercih edilir
    finally:
        center.shutdown()


def test_duzeltme_ilk_yazana_ya_da_daha_iyi_modele_gider():
    """Tam deneme: onaylı frontend'in düzeltmesi daha zayıf modele (gemma3) gitti ve bozuldu."""
    clock = Clock()
    scores = {"qwen2.5-coder:7b": {"coding": 79, "reasoning": 73, "context": 73},
              "gemma3:4b": {"coding": 76, "reasoning": 73, "context": 73}}
    pool = TeamPool(model_scores=scores, clock=clock)
    pool.touch("esra", "qwen2.5-coder:7b")
    pool.touch("merve", "gemma3:4b")
    fix = {"task_id": "F2", "title": "frontend", "category": "frontend",
           "weights": {"coding": 1}, "context": {"previous_agent": "ekip/esra"}}
    assert pool.assign(dict(task("X"), weights={"coding": 1})) == "esra"  # esra meşgul
    pool.next_for("esra")
    assert pool.assign(fix) is None                     # merve boş ama düzeltme esra'yı bekler
    assert pool.next_for("merve") == (None, False)      # sıradaki düzeltmeyi merve alamaz
    pool.complete("ekip/esra", "X", ok=True)
    assert pool.next_for("esra", busy=False) == (fix, True)
    # ilk yazan bağlı değilse en az onun kadar iyi model alır; daha zayıfı almaz
    clock.t += 50   # esra 45 sn'den uzun süredir sormuyor
    pool.touch("merve", "gemma3:4b")
    assert pool.assign(dict(fix, task_id="F3")) is None
    pool.touch("okan", "qwen2.5-coder:7b")
    assert pool.assign(dict(fix, task_id="F4")) == "okan"
    # düzeltme olmayan görevler etkilenmez
    assert pool.assign(dict(task("Y"), weights={"coding": 1})) == "merve"


def test_baglantisi_kopti_sanilan_bilgisayarin_gec_sonucu_kabul_edilir(master):
    """Tam denemede yük altındaki bilgisayar 15 sn soramadı, görevi başkasına verildi; sonucu
    gelince 409 ile reddedildi. Artık ilk gelen geçerli sonuç kabul edilir, diğerininki yok
    sayılır ve o bilgisayar boşa çıkar."""
    center, url, db_path = master
    center.pool_next("esra", "m")
    center.pool_next("okan", "m")
    info = center.run("Basit bir not uygulaması", mode="mock")
    holder = next(n for n in ("esra", "okan") if center.pool.members[n]["outbox"])
    other = "okan" if holder == "esra" else "esra"
    task_msg = center.pool_next(holder, "m")["task"]            # holder görevi aldı
    wire = task_msg["task_id"]
    center.pool.members[holder]["last_seen"] = 0                 # Master holder'ı koptu sandı
    got = center.pool_next(other, "m")["task"]                   # görev other'a verildi
    assert got["task_id"] == wire

    def result(agent):
        return protocol.make_task_result(task_id=wire, agent_name="ekip/" + agent, status="done",
                                         files={"database/schema.sql": "x"}, summary="ok")
    first = center.handle_result(result(holder))                 # koptu sanılan önce bitirdi
    assert first["recorded"] and first["agent_name"] == "ekip/" + holder
    second = center.handle_result(result(other))                 # 409 değil, yok sayılır
    assert second["recorded"] is False
    assert center.pool.members[other]["running"] is None         # boşa çıktı
    assert any("geç gelen sonuç kabul edildi" in e["message"] for e in center.events.since(0))
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("""SELECT a.agent_name FROM task_routing tr JOIN agents a ON a.id = tr.agent_id
                               JOIN tasks t ON t.id = tr.task_id WHERE t.task_id = ?""",
                            (wire,)).fetchone()[0] == "ekip/" + holder


# ---------------------------------------------------------------- sıradaki görev kime gider
def _kopan_gorev(clock, pool, kaybeden="esra"):
    """kaybeden görevi alır, sonra sessiz kalır; görev ortak sıraya döner."""
    assert pool.assign(task("T1")) == kaybeden
    pool.next_for(kaybeden)
    clock.t += 20


def test_siradaki_gorev_ilk_sorana_degil_en_uygun_bostakine_gider():
    clock, events = Clock(), []
    pool = TeamPool(on_event=lambda *a, **k: events.append(a),
                    model_scores={**SCORES, "orta-model": {"coding": 70, "reasoning": 60, "context": 60}},
                    offline_after=15, clock=clock)
    pool.touch("esra", "iyi-model")
    _kopan_gorev(clock, pool)                      # esra görevi aldı ve koptu
    pool.touch("okan", "zayif-model")
    pool.touch("melisa", "orta-model")
    # okan önce soruyor ama melisa'nın modeli bu işe daha uygun
    assert pool.next_for("okan") == (None, False)
    # ona sıradan ayrılmıştı: True, Master atamayı veritabanında melisa'ya çevirsin
    assert pool.next_for("melisa") == (task("T1"), True)
    assert any("en uygun bilgisayara ayrıldı: melisa" in e[1] for e in events)


def test_gorev_yalnizca_bir_bilgisayara_verilir():
    clock = Clock()
    pool = TeamPool(model_scores={**SCORES, "orta-model": {"coding": 70, "reasoning": 60, "context": 60}},
                    offline_after=15, clock=clock)
    pool.touch("esra", "iyi-model")
    _kopan_gorev(clock, pool)
    pool.touch("okan", "zayif-model")
    pool.touch("melisa", "orta-model")
    alanlar = []
    for _ in range(3):                             # herkes birkaç kez soruyor
        for ad in ("okan", "melisa"):
            payload, _ = pool.next_for(ad)
            if payload:
                alanlar.append(ad)
    assert alanlar == ["melisa"]                   # tek kişi, bir kez
    assert pool.snapshot()["waiting"] == 0


def test_gorevi_kaybeden_baska_biri_varken_yeniden_secilmez():
    clock = Clock()
    pool = TeamPool(model_scores=SCORES, offline_after=15, clock=clock)
    pool.touch("esra", "iyi-model")
    _kopan_gorev(clock, pool)
    pool.touch("okan", "zayif-model")
    pool.next_for("okan", busy=True)               # okan meşgul; esra'nın görevi sıraya döner
    pool.touch("esra", "iyi-model")                # esra geri döndü; modeli daha iyi
    assert pool.next_for("esra") == (None, False)  # ama görevi bir kez kaybetti
    assert pool.next_for("okan") == (task("T1"), True)


def test_gorevi_kaybeden_tek_basinaysa_yine_alir():
    clock = Clock()
    pool = TeamPool(model_scores=SCORES, offline_after=15, clock=clock)
    pool.touch("esra", "iyi-model")
    _kopan_gorev(clock, pool)
    pool.next_for("kimse")                         # yoklama: esra'nın görevi sıraya döner
    pool.touch("esra", "iyi-model")                # ekipte başka kimse yok
    assert pool.next_for("esra") == (task("T1"), True)


def test_esit_puanda_daha_az_is_yapan_secilir():
    clock = Clock()
    pool = TeamPool(model_scores=SCORES, offline_after=15, clock=clock)
    pool.touch("esra", "iyi-model")
    _kopan_gorev(clock, pool)
    pool.touch("okan", "iyi-model")
    pool.touch("melisa", "iyi-model")
    pool.members["okan"]["done"] = 3               # okan daha çok iş yapmış
    assert pool.next_for("okan") == (None, False)
    assert pool.next_for("melisa") == (task("T1"), True)


def test_uctan_uca_kopan_bilgisayarin_gorevi_en_uygun_tek_bilgisayara_gider(master):
    """Uçtan uca (gerçek panel, HTTP, 3 bilgisayar): backend görevini alan bilgisayarın
    bağlantısı görev ortasında kopar (ayrılma mesajı göndermeden susar). Görev boştaki iki
    bilgisayardan model puanı göreve en uygun olana, yalnızca ona ve bir kez gider; kopan
    bilgisayar görevi bir daha almaz ve zincir tamamlanır."""
    from types import SimpleNamespace
    center, url, db_path = master
    kim_yapti = []                       # backend'i çalıştıran bilgisayarlar, sırayla
    birak = threading.Event()

    def rol_yukleyici(ad):
        def yukle(category):
            def run(t, ctx, llm):
                if category == "backend":
                    kim_yapti.append(ad)
                    if len(kim_yapti) == 1:      # ilk alan görevin ortasında kopacak
                        birak.wait(30)
                        return {"status": "failed", "error": "eski deneme"}
                return {"status": "done", "files": {f"{category}/{ad}.txt": "ok"}}
            return SimpleNamespace(run=run)
        return yukle

    modeller = {"esra": "qwen2.5-coder:7b", "melisa": "gemma3:4b", "okan": "qwen3.5:4b"}
    workers = {ad: worker(url, ad, model) for ad, model in modeller.items()}
    for ad, w in workers.items():
        w.runner.role_loader = rol_yukleyici(ad)
        w.start()
    try:
        assert wait_for(lambda: center.pool.snapshot()["active"] == 3)
        center.pool.offline_after = 5.0          # testte 45 sn yerine
        req_id = center.run("Basit bir not uygulaması", mode="ollama_yok")["requirement_id"]

        assert wait_for(lambda: len(kim_yapti) == 1, 30), center.events.since(0)[-10:]
        kopan = kim_yapti[0]
        workers[kopan]._stop.set()               # ayrılma mesajı yok: bağlantı koptu
        workers[kopan]._thread.join(timeout=5)

        def durumlar():
            with sqlite3.connect(db_path) as conn:
                return dict(conn.execute("SELECT category, status FROM tasks WHERE requirement_id = ?",
                                         (req_id,)).fetchall())
        assert wait_for(lambda: set(durumlar().values()) == {"done"}, 40), (durumlar(), kim_yapti,
                                                                  [e["message"] for e in center.events.since(0)][-8:])

        # görev bir kez ve kopmayanlardan birine gitti
        assert len(kim_yapti) == 2 and kim_yapti[1] != kopan, kim_yapti
        # giden bilgisayar, kalan ikisi içinde backend için puanı en yüksek olan
        with sqlite3.connect(db_path) as conn:
            payload = json.loads(conn.execute(
                """SELECT tr.payload FROM task_routing tr JOIN tasks t ON t.id = tr.task_id
                   WHERE t.requirement_id = ? AND t.category = 'backend' ORDER BY tr.id""",
                (req_id,)).fetchone()[0])
        kalanlar = [ad for ad in modeller if ad != kopan]
        puan = {ad: center.pool._score(center.pool.skills_for(modeller[ad]), payload.get("weights"))
                for ad in kalanlar}
        assert kim_yapti[1] == max(kalanlar, key=puan.get), (kopan, puan, kim_yapti)
        assert center.pool.snapshot()["waiting"] == 0
    finally:
        birak.set()
        for w in workers.values():
            w.stop()
