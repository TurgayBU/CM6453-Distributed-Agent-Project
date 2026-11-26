"""Panelden ağ modu değiştirme: Yerel (ajanlar bu bilgisayarda) / Tailscale (ekip bilgisayarları)."""
import socket
import sqlite3
import sys
import threading
from pathlib import Path

import pytest
import requests

import control_center
from control_center import ControlCenter, detect_tailscale_ip

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
sys.path.insert(0, str(DB_DIR))
sys.path.insert(0, str(ROOT / "requirements-service"))
from seed_agents import seed_agents  # noqa: E402
import server as panel  # noqa: E402

UNREACHABLE = "http://192.0.2.10"  # TEST-NET: kimse cevap vermez


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "agents.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
    return path


@pytest.fixture
def cc(db_path, monkeypatch):
    """Yerel modda iki ajan; Tailscale modunda agent_melisa uzak, agent_merve yerel kalır."""
    monkeypatch.setattr(control_center, "detect_tailscale_ip", lambda: "100.76.63.71")
    melisa, merve = free_port(), free_port()
    endpoints = {
        "local": {"agent_melisa": f"http://localhost:{melisa}", "agent_merve": f"http://localhost:{merve}"},
        "tailscale": {"agent_melisa": f"{UNREACHABLE}:{melisa}", "agent_merve": f"http://localhost:{merve}"},
    }
    center = ControlCenter(db_path, master_url="http://127.0.0.1:8000", network="local",
                           network_endpoints=endpoints)
    center.start_local_agents()
    center.ports = {"agent_melisa": melisa, "agent_merve": merve}
    yield center
    center.shutdown()


def test_tailscale_ip_bulma(monkeypatch):
    class FakeSocket:
        def __init__(self, ip): self.ip = ip
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def connect(self, addr): pass
        def getsockname(self): return (self.ip, 5000)

    # macOS yedek yolları (ifconfig / tailscale komutu) bu testte devre dışı
    monkeypatch.setattr(control_center, "_interface_tailscale_ip", lambda: None)
    monkeypatch.setattr(control_center, "_cli_tailscale_ip", lambda: None)
    monkeypatch.setattr(control_center, "_ts_cache", {"at": 0.0, "ip": None})
    monkeypatch.setattr(control_center.time, "monotonic", lambda: 0.0)  # önbellek hep boş
    monkeypatch.setattr(control_center.socket, "socket", lambda *a: FakeSocket("100.76.63.71"))
    assert detect_tailscale_ip() == "100.76.63.71"
    monkeypatch.setattr(control_center.socket, "socket", lambda *a: FakeSocket("192.168.1.20"))
    assert detect_tailscale_ip() is None  # ev ağı IP'si Tailscale değil

    def no_route(*a):
        raise OSError("Network is unreachable")
    monkeypatch.setattr(control_center.socket, "socket", no_route)
    assert detect_tailscale_ip() is None


def test_baslangic_modu_endpointlerden_anlasilir(db_path):
    from shared import config
    assert ControlCenter(db_path).network == "local"
    assert ControlCenter(db_path, endpoints=config.TAILSCALE_ENDPOINTS).network == "tailscale"


def test_tailscalee_gecince_uzak_ajan_durur_yerel_kalir(cc):
    assert sorted(cc.local) == ["agent_melisa", "agent_merve"]
    merve_agent = cc.local["agent_merve"].agent
    info = cc.set_network("tailscale")
    assert info["mode"] == "tailscale" and cc.network == "tailscale"
    assert sorted(cc.local) == ["agent_merve"]               # melisa artık uzakta
    assert cc.local["agent_merve"].agent is merve_agent      # yerel ajan yeniden başlatılmadı
    assert port_free(cc.ports["agent_melisa"])               # melisa'nın portu bırakıldı
    assert cc.endpoints["agent_melisa"].startswith(UNREACHABLE)
    assert cc.status["agent_melisa"] == "offline"            # uzak ajan henüz başlatılmadı
    messages = [e["message"] for e in cc.events.since(0)]
    assert any("Ağ modu: Tailscale" in m for m in messages)
    assert any("agent_melisa uzak ajan olarak izleniyor" in m for m in messages)


def test_yerele_donunce_ajan_yeniden_baslar(cc):
    cc.set_network("tailscale")
    cc.set_network("local")
    assert sorted(cc.local) == ["agent_melisa", "agent_merve"]
    assert cc.local["agent_melisa"].running
    assert cc.status["agent_melisa"] == "online"


def test_ayni_moda_gecmek_bir_sey_degistirmez(cc):
    before = len(cc.events.since(0))
    assert cc.set_network("local")["mode"] == "local"
    assert len(cc.events.since(0)) == before


def test_gecersiz_mod_ve_yapim_sirasinda_gecis(cc, db_path):
    with pytest.raises(ValueError):
        cc.set_network("lan")
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO requirements (requirement_text) VALUES ('x')")
        conn.execute("INSERT INTO tasks (task_id, requirement_id, category, title, description, status) "
                     "VALUES ('t1', 1, 'backend', 'API', 'x', 'in_progress')")
    with pytest.raises(RuntimeError, match="Yapım sürerken"):
        cc.set_network("tailscale")
    assert cc.network == "local" and sorted(cc.local) == ["agent_melisa", "agent_merve"]


def test_ajan_sahiplerinin_komutlari(cc):
    info = cc.network_info(8000)
    assert info["panel_url"] == "http://100.76.63.71:8000"
    agents = {a["agent_name"]: a for a in info["agents"]}
    melisa = agents["agent_melisa"]
    assert melisa["remote"] and melisa["model"] and melisa["category"] == "frontend"
    for part in ("--name agent_melisa", "--category frontend", f"--port {cc.ports['agent_melisa']}",
                 f"--model {melisa['model']}", "--master-url http://100.76.63.71:8000"):
        assert part in melisa["command"]
    assert agents["agent_merve"]["remote"] is False and agents["agent_merve"]["command"] is None


@pytest.fixture
def panel_server(cc, db_path):
    srv = panel.make_server("127.0.0.1", 0, db_path=db_path, control=cc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    session = requests.Session()
    session.trust_env = False
    yield srv, session, f"http://127.0.0.1:{srv.server_port}/api"
    srv.shutdown()
    srv.server_close()


def test_api_ag_modu(panel_server, cc, monkeypatch):
    srv, s, base = panel_server
    # Tailscale IP'si yoksa uyarı verir (dinleyici açılamaz)
    monkeypatch.setattr(control_center, "detect_tailscale_ip", lambda: None)
    assert s.get(f"{base}/system", timeout=5).json()["network"]["mode"] == "local"
    r = s.post(f"{base}/network", json={"mode": "tailscale"}, timeout=10)
    assert r.status_code == 200
    data = r.json()
    assert data["mode"] == "tailscale" and data["reachable"] is False
    assert "Tailscale IP'si bulunamadı" in data["warning"]
    assert s.get(f"{base}/system", timeout=5).json()["network"]["mode"] == "tailscale"
    assert s.post(f"{base}/network", json={"mode": "x"}, timeout=5).status_code == 400
    assert s.post(f"{base}/network", json={"mode": "local"}, timeout=10).json()["mode"] == "local"


def test_api_tailscale_ipsinde_ek_dinleyici(panel_server, cc, monkeypatch):
    """Panel 127.0.0.1'de dinlerken uzak ajanlar için Tailscale IP'sinde ikinci dinleyici açılır."""
    srv, s, base = panel_server
    ip = "127.0.0.2"  # Linux'ta tüm 127/8 kullanılabilir; macOS'ta yok, orada atlanır
    try:
        with socket.socket() as probe:
            probe.bind((ip, 0))
    except OSError:
        pytest.skip(f"{ip} bu sistemde kullanılamıyor")
    monkeypatch.setattr(control_center, "detect_tailscale_ip", lambda: ip)
    data = s.post(f"{base}/network", json={"mode": "tailscale"}, timeout=10).json()
    assert data["reachable"] is True and data["panel_url"] == f"http://{ip}:{srv.server_port}"
    # uzak ajan sonucunu bu adrese gönderebilir
    assert s.get(f"http://{ip}:{srv.server_port}/api/system", timeout=5).status_code == 200
    s.post(f"{base}/network", json={"mode": "local"}, timeout=10)
    assert cc.extra_listeners == {}
    with pytest.raises(requests.ConnectionError):
        s.get(f"http://{ip}:{srv.server_port}/api/system", timeout=2)


def test_ip_sonradan_bulununca_dinleyici_kendiliginden_acilir(panel_server, cc, monkeypatch):
    """Ekip'e geçildiğinde Tailscale IP'si yoktu (Tailscale kapalı / macOS'ta bulunamadı);
    IP bulununca panel durumu istendiğinde dinleyici kendiliğinden açılır."""
    srv, s, base = panel_server
    ip = "127.0.0.2"
    try:
        with socket.socket() as probe:
            probe.bind((ip, 0))
    except OSError:
        pytest.skip(f"{ip} bu sistemde kullanılamıyor")
    current = {"ip": None}
    monkeypatch.setattr(control_center, "detect_tailscale_ip", lambda: current["ip"])
    data = s.post(f"{base}/network", json={"mode": "team"}, timeout=10).json()
    assert data["reachable"] is False and "bulunamadı" in data["warning"]
    current["ip"] = ip                                  # Tailscale bağlandı
    net = s.get(f"{base}/system", timeout=5).json()["network"]
    assert net["reachable"] is True and "açılamadı" not in net.get("warning", "")
    assert "bulunamadı" not in net.get("warning", "")
    assert s.get(f"http://{ip}:{srv.server_port}/api/system", timeout=5).status_code == 200
    s.post(f"{base}/network", json={"mode": "local"}, timeout=10)


def test_dinleyici_acilamazsa_sebep_uyarida(panel_server, cc, monkeypatch):
    srv, s, base = panel_server
    monkeypatch.setattr(control_center, "detect_tailscale_ip", lambda: "203.0.113.7")  # bu makinede yok
    s.post(f"{base}/network", json={"mode": "team"}, timeout=10)
    for _ in range(3):
        net = s.get(f"{base}/system", timeout=5).json()["network"]
    assert net["reachable"] is False and "203.0.113.7" in net["warning"]
    errors = [e for e in cc.events.since(0) if e["kind"] == "error" and "203.0.113.7" in e["message"]]
    assert len(errors) == 1                              # her denemede olay akışına yazılmaz
    s.post(f"{base}/network", json={"mode": "local"}, timeout=10)


def test_ekip_arkadasi_yanlislikla_ekip_secerse_uyari_yol_gosterir(panel_server, cc, monkeypatch):
    """Mahmut'un panelinde sağ üstten 'Ekip' seçildi: bilgisayarı boş bir ekibin Master'ı
    oldu ve uyarı 'config.PANEL_TAILSCALE_IP'yi güncelleyin' diyordu. Artık ne yapacağını söyler."""
    srv, s, base = panel_server
    monkeypatch.setattr(control_center, "detect_tailscale_ip", lambda: "100.104.232.0")
    cc.extra_listeners["100.104.232.0"] = None  # dinleyici açılmış say (bu makinede o IP yok)
    try:
        net = s.post(f"{base}/network", json={"mode": "team"}, timeout=10).json()
        assert net["other_master"] == config.PANEL_TAILSCALE_IP
        assert "Yerel'e geçin" in net["warning"] and "Ekibe katıl" in net["warning"]
        assert "100.104.232.0" in net["warning"] and "config" not in net["warning"]
    finally:
        cc.extra_listeners.clear()
        s.post(f"{base}/network", json={"mode": "local"}, timeout=10)
