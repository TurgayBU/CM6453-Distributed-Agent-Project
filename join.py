"""
Ajanı ekibin Tailscale ağına bağlar ve başlatır (ajan sahipleri için).

    python3 join.py                 # ajanı Tailscale IP'sinden bulur, kontrol eder, başlatır
    python3 join.py agent_esra      # ajanı elle seç
    python3 join.py --kisayol       # masaüstüne çift tıklanan kısayol koyar

Yaptıkları (sırayla):
1. Bu bilgisayarın Tailscale IP'sini bulur; config.TAILSCALE_ENDPOINTS'te bu IP'ye
   ait ajanı seçer (bulamazsa sorar, seçimi hatırlar).
2. WSL içindeyse Windows'taki Tailscale'e "bu porta gelenleri WSL'e ilet" der
   (tailscale serve). Böylece panel WSL'deki ajana ulaşır.
3. Ollama'ya ulaşılıyor mu, ajanın modeli indirilmiş mi bakar; model yoksa indirir.
4. Panele (Master) ulaşılıyor mu bakar; ulaşılamıyorsa nedenini söyler ama ajanı
   yine de başlatır (panel açılınca kendiliğinden bağlanır).
5. Ajanı doğru ad, kategori, port, model ve panel adresiyle başlatır.
"""
import argparse
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
sys.path.insert(0, str(ROOT / "worker-agents" / "database-agent" / "db"))

import requests  # noqa: E402

from shared import config  # noqa: E402

STATE_FILE = Path.home() / ".cm6453" / "agent.json"
TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")
WINDOWS_TAILSCALE = "/mnt/c/Program Files/Tailscale/tailscale.exe"
PANEL_PORT = 8000

GREEN, YELLOW, RED, DIM, END = "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[0m"
if os.name == "nt" or not sys.stdout.isatty():
    GREEN = YELLOW = RED = DIM = END = ""


def ok(msg):
    print(f"{GREEN}✓{END} {msg}")


def warn(msg):
    print(f"{YELLOW}!{END} {msg}")


def fail(msg):
    print(f"{RED}✗{END} {msg}")


# ---------------------------------------------------------------- ortam
def is_wsl(proc_version: Optional[str] = None) -> bool:
    if proc_version is None:
        try:
            proc_version = Path("/proc/version").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return False
    return "microsoft" in proc_version.lower()


def tailscale_cli(wsl: bool) -> Optional[str]:
    """Kullanılacak tailscale komutu. WSL'de Windows'taki tailscale.exe tercih edilir
    (Tailscale genellikle Windows'a kurulu)."""
    if wsl:
        exe = shutil.which("tailscale.exe") or (WINDOWS_TAILSCALE if Path(WINDOWS_TAILSCALE).exists() else None)
        if exe:
            return exe
    return shutil.which("tailscale") or (
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
        if Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale").exists() else None)


def run(cmd: list, timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def tailscale_ip(cli: Optional[str]) -> Optional[str]:
    if not cli:
        return None
    try:
        out = run([cli, "ip", "-4"]).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.split():
        try:
            if ipaddress.ip_address(line.strip()) in TAILSCALE_RANGE:
                return line.strip()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- ajan seçimi
def agents() -> dict:
    from seed_agents import AGENTS
    from import_model_scores import AGENT_MODELS
    out = {}
    for name, url in config.TAILSCALE_ENDPOINTS.items():
        parsed = urlparse(url)
        out[name] = {"name": name, "category": AGENTS.get(name), "model": AGENT_MODELS.get(name),
                     "host": parsed.hostname, "port": parsed.port}
    return out


def agent_for_ip(ip: Optional[str], all_agents: dict) -> Optional[str]:
    if not ip:
        return None
    matches = [n for n, a in all_agents.items() if a["host"] == ip]
    return matches[0] if len(matches) == 1 else None


def load_choice() -> Optional[str]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")).get("agent")
    except (OSError, ValueError):
        return None


def save_choice(name: str) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps({"agent": name}), encoding="utf-8")
    except OSError:
        pass


def ask_agent(all_agents: dict) -> str:
    names = sorted(all_agents)
    print("\nHangi ajansın?")
    for i, n in enumerate(names, 1):
        a = all_agents[n]
        print(f"  {i}) {n}  ({a['category']}, {a['model']})")
    while True:
        choice = input("Numara: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(names):
            return names[int(choice) - 1]


# ---------------------------------------------------------------- kontroller
def ensure_wsl_forward(cli: Optional[str], port: int) -> bool:
    """WSL içindeki ajanın portunu Windows'taki Tailscale'den WSL'e iletir."""
    if not cli:
        fail("Windows'taki tailscale.exe bulunamadı; yönlendirme açılamadı.")
        print(f"   Windows PowerShell'de çalıştır: tailscale serve --bg --tcp {port} tcp://localhost:{port}")
        return False
    try:
        status = run([cli, "serve", "status"]).stdout
    except (OSError, subprocess.SubprocessError):
        status = ""
    if re.search(rf"\b{port}\b", status) and "localhost" in status:
        ok(f"Tailscale yönlendirmesi zaten açık (port {port} → WSL)")
        return True
    try:
        res = run([cli, "serve", "--bg", "--tcp", str(port), f"tcp://localhost:{port}"], timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        res = subprocess.CompletedProcess([], 1, "", str(exc))
    if res.returncode == 0:
        ok(f"Tailscale yönlendirmesi açıldı (port {port} → WSL)")
        return True
    detail = (res.stderr or res.stdout or "").strip().splitlines()
    fail("Tailscale yönlendirmesi açılamadı" + (f": {detail[-1]}" if detail else "."))
    print(f"   Windows PowerShell'de (gerekirse yönetici olarak) çalıştır:\n"
          f"   tailscale serve --bg --tcp {port} tcp://localhost:{port}")
    return False


def wsl_windows_host() -> Optional[str]:
    """WSL'den Windows'a giden adres (varsayılan ağ geçidi)."""
    try:
        out = run(["ip", "route"]).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", out)
    return m.group(1) if m else None


def ollama_models(url: str) -> Optional[list]:
    try:
        r = requests.get(f"{url}/api/tags", timeout=3)
        r.raise_for_status()
        return [m.get("name", "") for m in r.json().get("models", [])]
    except (requests.RequestException, ValueError):
        return None


def find_ollama(wsl: bool) -> tuple:
    """(adres, modeller). WSL'de Ollama Windows'taysa Windows adresini de dener."""
    candidates = [config.OLLAMA_HOST]
    if wsl:
        host = wsl_windows_host()
        if host:
            candidates.append(f"http://{host}:11434")
    for url in candidates:
        models = ollama_models(url)
        if models is not None:
            return url, models
    return None, None


def has_model(models: list, model: str) -> bool:
    want = model if ":" in model else f"{model}:latest"
    return any(m == want or m == model for m in models)


def pull_model(url: str, model: str) -> bool:
    print(f"   {model} indiriliyor (birkaç dakika sürebilir)...")
    if shutil.which("ollama") and url == config.OLLAMA_HOST:
        return subprocess.call(["ollama", "pull", model]) == 0
    try:
        with requests.post(f"{url}/api/pull", json={"model": model}, stream=True, timeout=3600) as r:
            last = ""
            for line in r.iter_lines():
                status = json.loads(line).get("status", "") if line else ""
                if status and status != last:
                    print(f"   {DIM}{status}{END}")
                    last = status
            return r.ok
    except (requests.RequestException, ValueError) as exc:
        fail(f"Model indirilemedi: {exc}")
        return False


def panel_reachable(url: str) -> tuple:
    try:
        requests.get(f"{url}/api/system", timeout=4)
        return True, ""
    except requests.ConnectionError as exc:
        text = str(exc)
        if "refused" in text.lower():
            return False, ("panel açık değil ya da Tailscale modunda değil. Turgay paneli "
                           "'python3 start.py --tailscale' ile açmalı ya da sağ üstten Tailscale'e geçmeli.")
        return False, "panelin bilgisayarına ulaşılamıyor (kapalı, uykuda ya da Tailscale bağlı değil)."
    except requests.RequestException as exc:
        return False, str(exc)


# ---------------------------------------------------------------- kısayol
def desktop_dir(wsl: bool) -> Optional[Path]:
    if wsl:
        try:
            win = run(["powershell.exe", "-NoProfile", "-Command",
                       "[Environment]::GetFolderPath('Desktop')"]).stdout.strip()
            return Path(run(["wslpath", win]).stdout.strip()) if win else None
        except (OSError, subprocess.SubprocessError):
            return None
    if os.name == "nt":
        try:
            import ctypes.wintypes
            buf = ctypes.create_unicode_buffer(260)
            ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)  # CSIDL_DESKTOP
            return Path(buf.value)
        except (AttributeError, OSError):
            pass
    desktop = Path.home() / "Desktop"
    return desktop if desktop.is_dir() else None


def shortcut_content(kind: str, root: Path, python: str, distro: Optional[str] = None) -> tuple:
    """(dosya adı, içerik). kind: wsl | windows | mac | linux"""
    if kind == "wsl":
        return "CM6453 Ajan.bat", (
            "@echo off\r\n"
            "title CM6453 Ajan\r\n"
            f"wsl.exe {'-d ' + distro + ' ' if distro else ''}--cd \"{root}\" -- "
            f"bash -lc \"'{python}' join.py; echo; read -p 'Kapatmak icin Enter...'\"\r\n")
    if kind == "windows":
        return "CM6453 Ajan.bat", (
            "@echo off\r\n"
            "title CM6453 Ajan\r\n"
            f"cd /d \"{root}\"\r\n"
            f"\"{python}\" join.py\r\n"
            "pause\r\n")
    name = "CM6453 Ajan.command" if kind == "mac" else "cm6453-ajan.sh"
    return name, (
        "#!/bin/bash\n"
        f"cd \"{root}\"\n"
        f"\"{python}\" join.py\n"
        "read -p 'Kapatmak için Enter...'\n")


def make_shortcut(wsl: bool) -> Optional[Path]:
    kind = "wsl" if wsl else "windows" if os.name == "nt" else "mac" if platform.system() == "Darwin" else "linux"
    desktop = desktop_dir(wsl)
    if desktop is None:
        fail("Masaüstü klasörü bulunamadı.")
        return None
    name, content = shortcut_content(kind, ROOT, sys.executable, os.environ.get("WSL_DISTRO_NAME"))
    target = desktop / name
    target.write_text(content, encoding="utf-8", newline="")
    if kind in ("mac", "linux"):
        target.chmod(0o755)
    ok(f"Masaüstüne kısayol kondu: {target}")
    print("   Bundan sonra ajanı başlatmak için ona çift tıklaman yeterli.")
    return target


# ---------------------------------------------------------------- akış
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Ajanı ekibin Tailscale ağına bağlar ve başlatır.")
    p.add_argument("agent", nargs="?", help="Ajan adı (ör. agent_esra). Verilmezse Tailscale IP'sinden bulunur.")
    p.add_argument("--kisayol", action="store_true", help="Masaüstüne çift tıklanan kısayol koy ve çık")
    p.add_argument("--kontrol", action="store_true", help="Yalnızca kontrol et, ajanı başlatma")
    p.add_argument("--panel", default=f"http://{config.PANEL_TAILSCALE_IP}:{PANEL_PORT}",
                   help="Panel (Master) adresi")
    args = p.parse_args(argv)

    wsl = is_wsl()
    if args.kisayol:
        return 0 if make_shortcut(wsl) else 1

    print("CM6453 · ajan bağlanıyor\n")
    all_agents = agents()
    cli = tailscale_cli(wsl)
    ip = tailscale_ip(cli)
    if ip:
        ok(f"Tailscale bağlı, bu bilgisayarın adresi {ip}{' (Windows üzerinden, WSL)' if wsl else ''}")
    else:
        warn("Tailscale IP'si bulunamadı. Tailscale uygulaması açık ve giriş yapılmış mı?")

    name = args.agent or agent_for_ip(ip, all_agents) or load_choice()
    if name and name not in all_agents:
        fail(f"Bilinmeyen ajan: {name}")
        name = None
    if not name:
        name = ask_agent(all_agents)
    save_choice(name)
    agent = all_agents[name]
    ok(f"Ajan: {name} ({agent['category']}, {agent['model']}, port {agent['port']})")
    if ip and agent["host"] not in (ip, "localhost", "127.0.0.1"):
        warn(f"Panel bu ajanı {agent['host']} adresinde arıyor ama bu bilgisayar {ip}. "
             f"shared/config.py → TAILSCALE_ENDPOINTS'te {name} satırı güncellenmeli.")

    if wsl:
        ensure_wsl_forward(cli, agent["port"])

    ollama_url, models = find_ollama(wsl)
    if ollama_url is None:
        fail("Ollama'ya ulaşılamadı. Ollama uygulaması açık mı?")
        if wsl:
            print("   Ollama Windows'ta kuruluysa, WSL'den erişilebilmesi için Windows'ta OLLAMA_HOST=0.0.0.0\n"
                  "   ortam değişkenini ayarlayıp Ollama'yı yeniden başlat ya da Ollama'yı WSL'e kur:\n"
                  "   curl -fsSL https://ollama.com/install.sh | sh")
        print("   Sahte LLM ile denemelerde sorun olmaz; gerçek modda görevler başarısız olur.")
    else:
        ok(f"Ollama çalışıyor ({ollama_url})")
        if has_model(models, agent["model"]):
            ok(f"Model hazır: {agent['model']}")
        elif not args.kontrol:
            if pull_model(ollama_url, agent["model"]):
                ok(f"Model indirildi: {agent['model']}")
        else:
            warn(f"Model indirilmemiş: {agent['model']} (ollama pull {agent['model']})")

    reachable, why = panel_reachable(args.panel)
    if reachable:
        ok(f"Panele ulaşıldı: {args.panel}")
    else:
        warn(f"Panele ulaşılamadı ({args.panel}): {why}")
        if not args.kontrol:
            print("   Ajan yine de başlıyor; panel açılınca kendiliğinden bağlanır.")

    if args.kontrol:
        return 0
    argv_agent = ["--name", name, "--category", agent["category"], "--port", str(agent["port"]),
                  "--model", agent["model"], "--master-url", args.panel]
    if ollama_url and ollama_url != config.OLLAMA_HOST:
        argv_agent += ["--ollama", ollama_url]
    print(f"\n{GREEN}Ajan başlıyor.{END} Bu pencere açık kaldığı sürece ajan çalışır; kapatmak için Ctrl+C.\n")
    from agent_server import main as agent_main
    try:
        agent_main(argv_agent)
    except KeyboardInterrupt:
        print("\nAjan kapatıldı.")
    except OSError as exc:
        if "in use" in str(exc).lower() or getattr(exc, "errno", None) in (48, 98, 10048):
            fail(f"Port {agent['port']} kullanımda: bu ajan zaten açık olabilir. Diğer pencereyi kapat.")
            return 1
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
