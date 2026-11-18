"""start.py --tailscale: ajan adresleri, panel adresi ve ekibe yazdırılan komutlar."""
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import start  # noqa: E402
from shared import config  # noqa: E402


def test_tailscale_adresleri_ayni_ajanlari_kapsiyor():
    assert set(config.TAILSCALE_ENDPOINTS) == set(config.AGENT_ENDPOINTS)
    for url in config.TAILSCALE_ENDPOINTS.values():
        parsed = urlparse(url)
        assert parsed.scheme == "http" and parsed.port


def test_portlar_tek_bilgisayar_moduyla_ayni():
    """Ajan sahibi her iki modda da aynı portu kullansın."""
    for name, url in config.AGENT_ENDPOINTS.items():
        assert urlparse(config.TAILSCALE_ENDPOINTS[name]).port == urlparse(url).port


def test_ekibe_yazdirilan_komutlar():
    text = start.tailscale_instructions(config.TAILSCALE_ENDPOINTS, 8000)
    master = f"http://{config.PANEL_TAILSCALE_IP}:8000"
    assert master in text
    for name, url in config.TAILSCALE_ENDPOINTS.items():
        host = urlparse(url).hostname
        if host in ("localhost", "127.0.0.1"):
            assert f"{name}: bu bilgisayarda başlatılıyor" in text
            continue
        line = next(ln for ln in text.splitlines() if ln.strip().startswith(name))
        assert f"--name {name}" in line
        assert f"--port {urlparse(url).port}" in line
        assert f"--master-url {master}" in line
        # gerçek modda modeli olmayan ajan görevi başarısız sayar
        assert "--model " in line and "--model ?" not in line
        assert f"--category {start.AGENT_CATEGORIES[name]}" in line


@pytest.mark.parametrize("argv, endpoints, host", [
    ([], config.AGENT_ENDPOINTS, "127.0.0.1"),
    (["--tailscale"], config.TAILSCALE_ENDPOINTS, "0.0.0.0"),
    (["--tailscale", "--host", "100.76.63.71"], config.TAILSCALE_ENDPOINTS, "100.76.63.71"),
    (["--host", "0.0.0.0"], config.AGENT_ENDPOINTS, "0.0.0.0"),
])
def test_start_secenekleri(monkeypatch, capsys, argv, endpoints, host):
    seen = {}

    class FakeControl:
        def __init__(self, db_path, endpoints=None, master_url=None, **kwargs):
            seen["endpoints"], seen["master_url"] = endpoints, master_url
            self.events = type("E", (), {"add": lambda *a, **k: None})()

        def start_local_agents(self): return []
        def poll_once(self): pass
        def start_polling(self): pass
        def shutdown(self): pass

    class FakeServer:
        def serve_forever(self): raise KeyboardInterrupt
        def server_close(self): pass

    def fake_make_server(h, port, db_path=None, control=None):
        seen["host"] = h
        return FakeServer()

    monkeypatch.setattr(start, "prepare_database", lambda path, fresh: "test")
    monkeypatch.setattr(start, "ControlCenter", FakeControl)
    monkeypatch.setattr(start.panel, "make_server", fake_make_server)
    start.main(argv + ["--no-browser"])
    assert seen["endpoints"] == endpoints
    assert seen["host"] == host
    # yerel ajanlar sonucu her zaman aynı bilgisayardaki panele gönderir
    assert seen["master_url"] == "http://127.0.0.1:8000"
    out = capsys.readouterr().out
    assert ("Tailscale modu" in out) == ("--tailscale" in argv)
