"""start.py'nin kullandığı kontrol merkezi ve panel API'si testleri.

Gerçek worker ajan sunucuları ve geçici bir SQLite dosyası kullanır; Ollama gerekmez.
"""
import json
import socket
import sqlite3
import sys
import threading
from contextlib import ExitStack
from pathlib import Path

import pytest
import requests

from agent_helpers import running_agent
from control_center import ControlCenter

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(DB_DIR))
sys.path.insert(0, str(ROOT / "requirements-service"))
from seed_agents import seed_agents  # noqa: E402
import server as panel  # noqa: E402

CATEGORIES = {"agent_melisa": "frontend", "agent_merve": "backend",
              "agent_esra": "database", "agent_okan": "testing",
              "agent_ilayda": "integration"}


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "agents.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
        conn.execute("UPDATE agents SET coding_score=75, reasoning_score=75, context_score=75")
    return path


@pytest.fixture
def system(db_path):
    """4 gerçek ajan + bunları izleyen kontrol merkezi."""
    with ExitStack() as stack:
        agents = {n: stack.enter_context(running_agent(n, c)) for n, c in CATEGORIES.items()}
        cc = ControlCenter(db_path, endpoints={n: url for n, (_, url) in agents.items()})
        cc.poll_once()
        yield cc, agents
        cc.shutdown()


def kinds(cc):
    return [e["kind"] for e in cc.events.since(0)]


def test_yoklama_durumlari_db_ye_yazar_ve_master_cevrimici(system, db_path):
    cc, _ = system
    with sqlite3.connect(db_path) as conn:
        durum = dict(conn.execute("SELECT agent_name, status FROM agents"))
    assert all(durum[n] == "online" for n in CATEGORIES)
    assert durum["agent_mahmut"] == "online"  # Master bu sürecin kendisi
    assert kinds(cc).count("status") == len(CATEGORIES)  # her ajan için bir "çevrimiçi" olayı


def test_run_gorevleri_dagitir_ve_protokol_mesajlarini_kaydeder(system):
    cc, agents = system
    sonuc = cc.run("Online kütüphane sistemi geliştir", mode="mock")
    # S3-07: database hemen gider, diğer 4 görev (S4-02 integration dahil) bağımlılığını bekler
    assert sonuc["sent"] == 1 and sonuc["waiting"] == 4 and sonuc["failed"] == 0
    assert {r["agent"] for r in sonuc["routes"]} == set(CATEGORIES)
    assert all(r["weights"] for r in sonuc["routes"])
    olaylar = kinds(cc)
    assert olaylar.count("assign") == 1 and olaylar.count("ack") == 1
    kuyruk = {n: len(a.list_tasks()) for n, (a, _) in agents.items()}
    assert sum(kuyruk.values()) == 1


def test_kisa_gereksinim_reddedilir(system):
    cc, _ = system
    with pytest.raises(ValueError, match="10 karakter"):
        cc.run("kısa")


def test_reset_kuyruk_ve_gecmisi_temizler(system, db_path):
    cc, agents = system
    cc.run("Online kütüphane sistemi geliştir")
    for agent, _ in agents.values():  # test ajanları cc.local'de değil, elle temizle
        agent.clear()
    cc.reset()
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert all(cc.status[n] == "online" for n in CATEGORIES)


def test_uzak_ajan_acilip_kapatilamaz(system):
    cc, _ = system
    with pytest.raises(KeyError):
        cc.set_power("agent_melisa", False)


def _bos_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_yerel_ajan_kapatilinca_gorev_failed_olur(db_path):
    port = _bos_port()
    cc = ControlCenter(db_path, endpoints={"agent_esra": f"http://localhost:{port}"})
    try:
        assert cc.start_local_agents() == ["agent_esra"]
        cc.poll_once()
        assert cc.status["agent_esra"] == "online"
        cc.set_power("agent_esra", False)
        assert cc.status["agent_esra"] == "offline"
        sonuc = cc.run("Online kütüphane sistemi geliştir")
        db = [r for r in sonuc["routes"] if r["category"] == "database"][0]
        assert db["status"] == "failed" and db["agent"] is None
        cc.set_power("agent_esra", True)
        assert cc.status["agent_esra"] == "online"
    finally:
        cc.shutdown()


@pytest.fixture
def panel_url(system, db_path):
    cc, _ = system
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/api"
    srv.shutdown()
    srv.server_close()
    panel.RequirementHandler.control = None


def test_panel_api_run_events_ve_ajanlar(panel_url):
    s = requests.Session()
    s.trust_env = False
    assert s.get(f"{panel_url}/system", timeout=10).json()["managed"] is True
    r = s.post(f"{panel_url}/run", json={"requirement": "Online kütüphane sistemi", "llm": "mock"},
               timeout=10)
    assert r.status_code == 200 and r.json()["sent"] == 1 and r.json()["waiting"] == 4
    olaylar = s.get(f"{panel_url}/events?after=0", timeout=5).json()
    assert any(e["kind"] == "assign" for e in olaylar)
    son = olaylar[-1]["id"]
    assert s.get(f"{panel_url}/events?after={son}", timeout=5).json() == []
    ajanlar = {a["agent_name"]: a for a in s.get(f"{panel_url}/agents", timeout=5).json()}
    assert ajanlar["agent_melisa"]["endpoint"].startswith("http://127.0.0.1")
    gorevler = s.get(f"{panel_url}/tasks", timeout=5).json()
    # S3-07: yalnızca database görevi gönderildi; diğerleri bekliyor (atanmış ajan yok)
    assert {g["assigned_agent"] for g in gorevler} == {"agent_esra", None}


def test_panel_api_hatali_istekler(panel_url):
    s = requests.Session()
    s.trust_env = False
    r = s.post(f"{panel_url}/run", json={"requirement": "kısa"}, timeout=5)
    assert r.status_code == 400 and "10 karakter" in r.json()["error"]
    r = s.post(f"{panel_url}/agents/power", json={"agent_name": "agent_yok", "on": True}, timeout=5)
    assert r.status_code == 400


def test_start_py_olmadan_kontrol_uclari_503(tmp_path):
    srv = panel.make_server("127.0.0.1", 0, db_path=tmp_path / "a.db")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        s = requests.Session()
        s.trust_env = False
        base = f"http://127.0.0.1:{srv.server_port}/api"
        assert s.get(f"{base}/system", timeout=5).json() == {"managed": False}
        r = s.post(f"{base}/run", data=json.dumps({"requirement": "x" * 20}), timeout=5)
        assert r.status_code == 503 and "start.py" in r.json()["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_gorev_rozeti_db_degil_ajanin_kuyrugundan_gelir(db_path):
    port = _bos_port()
    cc = ControlCenter(db_path, endpoints={"agent_esra": f"http://localhost:{port}"})
    try:
        cc.start_local_agents()
        cc.poll_once()
        cc.run("Online kütüphane sistemi geliştir")
        assert cc.agent_runtime("agent_esra")["current_task"] is not None
        cc.clear_queues()  # yeniden başlatma gibi: kuyruk boş, DB'de görev hâlâ in_progress
        assert cc.agent_runtime("agent_esra")["current_task"] is None
    finally:
        cc.shutdown()


def test_uzak_master_modeli_yerel_listeye_gore_dusurulmez(db_path, monkeypatch):
    """Master DGX gibi başka bir Ollama'daysa model orada yüklüdür: yerel listeye bakıp
    düşürmek yanlış olur (bu bilgisayarda qwen3:30b-a3b yok ama uzakta var)."""
    import control_center

    cc = ControlCenter(db_path)
    monkeypatch.setattr(cc, "_installed_models", lambda: ["qwen2.5-coder:7b"])
    monkeypatch.setattr(control_center.config, "MASTER_MODEL", "qwen3:30b-a3b")
    yapilan = {}

    class SahteIstemci:
        def __init__(self, model, base_url, **kwargs):
            yapilan.update(model=model, base_url=base_url)

    monkeypatch.setitem(sys.modules, "llm_client", type(sys)("llm_client"))
    sys.modules["llm_client"].OllamaClient = SahteIstemci

    monkeypatch.setattr(control_center.config, "MASTER_OLLAMA_HOST", "http://localhost:11500")
    cc._make_llm("ollama")
    assert yapilan == {"model": "qwen3:30b-a3b", "base_url": "http://localhost:11500"}

    # aynı bilgisayardaysa eski davranış: yüklü olmayan model yüklü olana düşer
    monkeypatch.setattr(control_center.config, "MASTER_OLLAMA_HOST", control_center.config.OLLAMA_HOST)
    cc._make_llm("ollama")
    assert yapilan["model"] == "qwen2.5-coder:7b"


def test_master_modeli_panelden_secilir(db_path, monkeypatch):
    """Ekip modunda Master'ı açılışta ya da panelden qwen2.5-coder:7b ile çalıştırabilmek (tek model
    bellekte); kart o modeli ve ölçülmüş puanlarını gösterir, yüklü olmayan model reddedilir."""
    from shared import config
    monkeypatch.setattr(config, "MASTER_MODEL", "qwen3.5:9b-q8_0")
    cc = ControlCenter(db_path, endpoints={})
    try:
        monkeypatch.setattr(cc, "_installed_models", lambda: ["qwen2.5-coder:7b", "qwen3.5:9b-q8_0"])
        info = cc.master_models()
        assert info == {"current": "qwen3.5:9b-q8_0", "installed": ["qwen2.5-coder:7b", "qwen3.5:9b-q8_0"]}
        assert cc.set_master_model("qwen2.5-coder:7b")["current"] == "qwen2.5-coder:7b"
        assert config.MASTER_MODEL == "qwen2.5-coder:7b"
        with sqlite3.connect(db_path) as conn:
            row = conn.execute("SELECT model_name, coding_score FROM agents WHERE agent_name='agent_mahmut'").fetchone()
        assert row[0] == "qwen2.5-coder:7b" and row[1] is not None   # Sprint 2'de ölçülmüş model
        with pytest.raises(ValueError, match="ollama pull gemma3:27b"):
            cc.set_master_model("gemma3:27b")
        assert config.MASTER_MODEL == "qwen2.5-coder:7b"
        assert any("Master modeli değişti" in str(e) for e in cc.events.since(0))
    finally:
        cc.shutdown()


def test_uzun_belge_satirlariyla_plana_gider_ve_gorev_bolme_zaman_asiminda_durmaz(db_path, monkeypatch):
    """11 Ara: SLMS belgesi yüklenince 'Ollama zaman aşımına uğradı.' — yerel 7B model ~9 KB belgeyi
    görevlere bölerken 120 sn'yi aştı. Ayrıca run() belgeyi tek satıra indiriyordu: başlıklar ve
    tablolar (sayfalar, kabul testleri) okunamıyordu."""
    import control_center
    from llm_client import LLMError

    spec = (Path(__file__).parent / "data" / "slms_spec.md").read_text(encoding="utf-8")
    cc = ControlCenter(db_path)
    calls = []

    class Yavas:
        def generate(self, prompt, **kwargs):
            calls.append(prompt)
            raise LLMError("Ollama zaman aşımına uğradı.")

    # uzun belge: model hiç çağrılmaz, standart görevler
    tasks = cc._break_down(Yavas(), spec, " ".join(spec.split()), "parca")
    assert {t["category"] for t in tasks} >= {"database", "backend", "frontend", "testing"} and calls == []
    # kısa gereksinimde model denenir; zaman aşımında standart görevlere düşülür
    tasks = cc._break_down(Yavas(), "Basit not uygulaması", "Basit not uygulaması", "parca")
    assert calls and {t["category"] for t in tasks} >= {"backend", "frontend"}
    assert any("standart görevler" in e["message"] for e in cc.events.since(0))

    seen = {}

    def plan(llm, text, **kwargs):
        seen["text"] = text
        raise RuntimeError("dur")
    monkeypatch.setattr(control_center, "make_plan", plan)
    cc._llm_factory = lambda mode: Yavas()
    with pytest.raises(RuntimeError, match="dur"):
        cc.run("\r\n" + spec.replace("\n", "\r\n"), mode="ollama", build_mode="parca")
    assert seen["text"] == "\n".join(line.rstrip() for line in spec.split("\n")).strip() and "\n### 3.2 Page 1: Add Book" in seen["text"]
