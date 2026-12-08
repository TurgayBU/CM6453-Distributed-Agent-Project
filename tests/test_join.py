"""join.py: ajan sahibinin bilgisayarında ajanı Tailscale ağına bağlayıp başlatan araç."""
import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import join  # noqa: E402
from shared import config  # noqa: E402


def fake_cli(tmp_path, ip_output="100.108.87.80\nfd7a:115c::1\n", status="", serve_rc=0):
    """tailscale yerine geçen küçük bir betik; çağrıları log dosyasına yazar."""
    log = tmp_path / "calls.log"
    script = tmp_path / "tailscale"
    script.write_text(
        "#!/bin/sh\n"
        f"echo \"$@\" >> '{log}'\n"
        "case \"$1\" in\n"
        f"  ip) printf '{ip_output}' ;;\n"
        f"  serve) if [ \"$2\" = status ]; then printf '{status}'; else exit {serve_rc}; fi ;;\n"
        "esac\n")
    script.chmod(0o755)
    return str(script), log


def test_wsl_algilama():
    assert join.is_wsl("Linux version 5.15.167.4-microsoft-standard-WSL2")
    assert not join.is_wsl("Linux version 6.8.0-45-generic (buildd@lcy02)")
    assert not join.is_wsl("Darwin")


@pytest.mark.skipif(os.name == "nt", reason="sahte tailscale bir sh betiği")
def test_tailscale_ip_okuma(tmp_path):
    cli, _ = fake_cli(tmp_path)
    assert join.tailscale_ip(cli) == "100.108.87.80"
    other = tmp_path / "ev-agi"
    other.mkdir()
    cli2, _ = fake_cli(other, ip_output="192.168.1.5\n")  # Tailscale'siz ev ağı IP'si
    assert join.tailscale_ip(cli2) is None
    assert join.tailscale_ip(None) is None


def test_ajan_ip_den_bulunur():
    agents = join.agents()
    assert set(agents) == set(config.TAILSCALE_ENDPOINTS)
    esra_host = agents["agent_esra"]["host"]
    assert join.agent_for_ip(esra_host, agents) == "agent_esra"
    assert join.agent_for_ip("100.1.2.3", agents) is None
    assert join.agent_for_ip(None, agents) is None
    for a in agents.values():
        assert a["category"] and a["model"] and a["port"]


@pytest.mark.skipif(os.name == "nt", reason="sahte tailscale bir sh betiği")
def test_wsl_yonlendirmesi_acilir(tmp_path, capsys):
    cli, log = fake_cli(tmp_path)
    assert join.ensure_wsl_forward(cli, 8103)
    calls = log.read_text().splitlines()
    assert calls == ["serve status", "serve --bg --tcp 8103 tcp://localhost:8103"]


@pytest.mark.skipif(os.name == "nt", reason="sahte tailscale bir sh betiği")
def test_yonlendirme_zaten_aciksa_tekrar_acilmaz(tmp_path):
    cli, log = fake_cli(tmp_path, status="|-- tcp://100.108.87.80:8103 (tailnet only)\\n|--> tcp://localhost:8103\\n")
    assert join.ensure_wsl_forward(cli, 8103)
    assert log.read_text().splitlines() == ["serve status"]


@pytest.mark.skipif(os.name == "nt", reason="sahte tailscale bir sh betiği")
def test_yonlendirme_acilamazsa_komutu_soyler(tmp_path, capsys):
    cli, _ = fake_cli(tmp_path, serve_rc=1)
    assert not join.ensure_wsl_forward(cli, 8103)
    assert "tailscale serve --bg --tcp 8103 tcp://localhost:8103" in capsys.readouterr().out
    assert not join.ensure_wsl_forward(None, 8103)


def test_model_eslestirme():
    assert join.has_model(["gemma3:4b", "qwen2.5-coder:7b"], "qwen2.5-coder:7b")
    assert join.has_model(["llama3:latest"], "llama3")
    assert not join.has_model(["gemma3:4b"], "gemma3:12b")


def test_panele_ulasilamayinca_sebep():
    reachable, why = join.panel_reachable("http://127.0.0.1:9")  # kapalı port
    assert not reachable and "Tailscale modunda" in why


def test_kisayol_icerikleri(tmp_path):
    name, bat = join.shortcut_content("wsl", Path("/home/esra/projects/CM6453"), "/home/esra/.venv/bin/python3", "Ubuntu")
    assert name == "CM6453 Ajan.bat" and "\r\n" in bat
    assert 'wsl.exe -d Ubuntu --cd "/home/esra/projects/CM6453"' in bat and "join.py" in bat
    name, bat = join.shortcut_content("windows", Path(r"C:\Users\merve\CM6453"), r"C:\py\python.exe")
    assert 'cd /d "C:\\Users\\merve\\CM6453"' in bat and '"C:\\py\\python.exe" join.py' in bat
    name, sh = join.shortcut_content("mac", Path("/Users/t/CM6453"), "/Users/t/CM6453/.venv/bin/python3")
    assert name == "CM6453 Ajan.command" and sh.startswith("#!/bin/bash") and "join.py" in sh


def test_mac_kisayolu_calistirilabilir(tmp_path, monkeypatch):
    monkeypatch.setattr(join, "desktop_dir", lambda wsl: tmp_path)
    monkeypatch.setattr(join.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(join.os, "name", "posix")
    target = join.make_shortcut(wsl=False)
    assert target == tmp_path / "CM6453 Ajan.command"
    assert stat.S_IMODE(target.stat().st_mode) & 0o111


@pytest.fixture
def started(monkeypatch, tmp_path):
    """Ajanı gerçekten başlatmadan join.main'in hangi ayarlarla başlattığını yakalar."""
    seen = {"forward": None}
    monkeypatch.setattr(join, "STATE_FILE", tmp_path / "agent.json")
    monkeypatch.setattr(join, "tailscale_cli", lambda wsl: "tailscale")
    monkeypatch.setattr(join, "tailscale_ip", lambda cli: join.agents()["agent_esra"]["host"])
    monkeypatch.setattr(join, "find_ollama", lambda wsl: (config.OLLAMA_HOST, ["qwen2.5-coder:7b"]))
    monkeypatch.setattr(join, "panel_reachable", lambda url: (True, ""))
    monkeypatch.setattr(join, "ensure_wsl_forward", lambda cli, port: seen.update(forward=port) or True)
    import agent_server
    monkeypatch.setattr(agent_server, "main", lambda argv: seen.update(argv=argv))
    return seen


def test_ajan_ip_den_bulunup_dogru_ayarlarla_baslar(started, monkeypatch):
    monkeypatch.setattr(join, "is_wsl", lambda: False)
    assert join.main([]) == 0
    argv = started["argv"]
    assert argv[:8] == ["--name", "agent_esra", "--category", "database", "--port", "8103",
                        "--model", "qwen2.5-coder:7b"]
    assert argv[argv.index("--master-url") + 1] == f"http://{config.PANEL_TAILSCALE_IP}:8000"
    assert "--ollama" not in argv
    assert started["forward"] is None  # WSL değil
    assert join.load_choice() == "agent_esra"  # seçim hatırlandı


def test_wslde_yonlendirme_ve_windows_ollamasi(started, monkeypatch):
    monkeypatch.setattr(join, "is_wsl", lambda: True)
    monkeypatch.setattr(join, "find_ollama", lambda wsl: ("http://172.20.0.1:11434", ["qwen2.5-coder:7b"]))
    join.main([])
    assert started["forward"] == 8103
    assert started["argv"][-2:] == ["--ollama", "http://172.20.0.1:11434"]


def test_kontrol_modu_ajani_baslatmaz(started, monkeypatch):
    monkeypatch.setattr(join, "is_wsl", lambda: False)
    assert join.main(["--kontrol"]) == 0
    assert "argv" not in started


def test_bilinmeyen_ip_de_hatirlanan_secim(started, monkeypatch):
    monkeypatch.setattr(join, "is_wsl", lambda: False)
    monkeypatch.setattr(join, "tailscale_ip", lambda cli: "100.1.2.3")
    join.save_choice("agent_merve")
    join.main([])
    assert started["argv"][1] == "agent_merve"


def test_master_bilgisayar_kendi_ekibine_kendi_adresiyle_katilir():
    """20261204: Master olan bilgisayarda 'Ekibe katıl' kartı tarayıcının hatırladığı eski bir
    Master adresini (başka ekip) kullandı; ekip arkadaşı bağlanamadı ("Master cevap vermedi").
    team_mode_here iken kayıtlı adres kullanılmaz, kendi adresi (default_master) gelir."""
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "web" / "js" / "join.js").read_text(encoding="utf-8")
    assert "const savedOk = !st.team_mode_here && saved.master_url" in js
    import pool_worker
    assert pool_worker.join_defaults(8000, team_mode_here=True)["default_master"] == "http://127.0.0.1:8000"
