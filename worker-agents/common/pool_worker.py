"""
"Ekibe katıl": bu bilgisayarı Master'ın ekip havuzuna ekler.

Panelde model seçilip "Aktif et"e basılınca PoolWorker başlar:
- Birkaç saniyede bir Master'a sorar: POST <master>/api/pool/next
  {"name", "model", "ip", "platform"}. Bu aynı zamanda "buradayım" sinyalidir.
- Master bir görev verirse (TASK_ASSIGN) görev her kategoriden olabilir: rolü
  (database/backend/frontend/testing) mevcut TaskRunner çalıştırır, sonuç
  POST <master>/api/results ile gider.
- Bağlantıyı hep bu bilgisayar açar; Master'ın bu bilgisayara bağlanması
  gerekmez (WSL, güvenlik duvarı, tailscale serve gerekmez).
"""
import logging
import platform as _platform
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent.parent
for p in (ROOT, ROOT / "master-agent", Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from shared import config, protocol  # noqa: E402
from agent_server import WorkerAgent  # noqa: E402
from task_runner import TaskRunner, ollama_llm_factory  # noqa: E402
from team_pool import MEMBER_PREFIX, clean_name  # noqa: E402

logger = logging.getLogger(__name__)
POLL_INTERVAL = 2.0


class PoolAgent(WorkerAgent):
    """Her kategoriden görev alabilen ajan. Kategorisi o an çalıştırdığı görevinkidir
    (TaskRunner rolü buna göre seçer). Aynı anda tek görev yapar."""

    def __init__(self, name: str, model_name: Optional[str] = None) -> None:
        super().__init__(name, protocol.WORKER_CATEGORIES[0], model_name=model_name, max_queue=1)

    @property
    def category(self) -> str:
        queue = getattr(self, "queue", None)
        return queue[0]["category"] if queue else "ekip"

    @category.setter
    def category(self, value) -> None:
        pass  # sabit kategori yok

    def receive_task(self, message: dict) -> dict:
        msg = protocol.validate_message(message, expected_type=protocol.TASK_ASSIGN)
        with self._lock:
            if any(t["task_id"] == msg["task_id"] for t in self.queue):
                return protocol.make_task_ack(msg["task_id"], self.name, accepted=True,
                                              reason="Görev zaten kuyrukta")
            if self.queue:
                return protocol.make_task_ack(msg["task_id"], self.name, accepted=False,
                                              reason="Başka bir görev çalışıyor")
            self.queue.append(msg)
            self._has_work.notify_all()
        return protocol.make_task_ack(msg["task_id"], self.name, accepted=True)


def device_name() -> str:
    return clean_name(socket.gethostname().split(".")[0]) or "bilgisayar"


def local_tailscale_ip() -> Optional[str]:
    """Bu bilgisayarın Tailscale IP'si (yalnızca gösterim için; bağlantıda kullanılmaz)."""
    try:
        from control_center import detect_tailscale_ip
        ip = detect_tailscale_ip()
        if ip:
            return ip
    except Exception:  # noqa: BLE001
        pass
    try:
        import join
        return join.tailscale_ip(join.tailscale_cli(join.is_wsl()))
    except Exception:  # noqa: BLE001
        return None


def ollama_models(url: str = config.OLLAMA_HOST) -> Optional[list]:
    try:
        r = requests.get(f"{url}/api/tags", timeout=3)
        r.raise_for_status()
        return sorted(m.get("name", "") for m in r.json().get("models", []) if m.get("name"))
    except (requests.RequestException, ValueError):
        return None


def find_ollama() -> tuple:
    """(adres, modeller). Önce config.OLLAMA_HOST (OLLAMA_HOST ortam değişkeni); WSL'de
    Ollama Windows'ta kuruluysa Windows'un adresi de denenir (ör. 192.168.176.1)."""
    candidates = [config.OLLAMA_HOST]
    try:
        import join
        if join.is_wsl():
            host = join.wsl_windows_host()
            if host:
                candidates.append(f"http://{host}:11434")
    except Exception:  # noqa: BLE001
        pass
    for url in candidates:
        models = ollama_models(url)
        if models is not None:
            return url, models
    return config.OLLAMA_HOST, None


def tailscale_peers() -> list:
    """Tailscale ağındaki diğer bilgisayarların IPv4 adresleri: `tailscale status --json`,
    olmazsa config'te bilinen ekip adresleri (PANEL_TAILSCALE_IP, TAILSCALE_ENDPOINTS)."""
    import ipaddress
    import json as _json
    import subprocess
    found = []
    try:
        import join
        cli = join.tailscale_cli(join.is_wsl())
        if cli:
            out = subprocess.run([cli, "status", "--json"], capture_output=True, text=True,
                                 timeout=5).stdout
            for peer in (_json.loads(out or "{}").get("Peer") or {}).values():
                for addr in peer.get("TailscaleIPs") or []:
                    if ipaddress.ip_address(addr).version == 4:
                        found.append(addr)
    except Exception:  # noqa: BLE001
        pass
    known = [config.PANEL_TAILSCALE_IP] + [str(e.get("host")) for e in
                                           getattr(config, "TAILSCALE_ENDPOINTS", {}).values()
                                           if isinstance(e, dict) and e.get("host")]
    return list(dict.fromkeys(found + known))[:40]


def find_masters(own_ip: Optional[str] = None, port: int = 8000, timeout: float = 1.5,
                 peers: Optional[list] = None, http=requests) -> list:
    """Ekip modu açık panelleri (Master'ları) bulur: her eşe GET /api/pool/info.
    Ekip modundaki panel Tailscale adresinde dinler; diğerleri cevap vermez.
    Döner: [{url, ip, name, members, waiting}] (en kalabalık ekip önce)."""
    from concurrent.futures import ThreadPoolExecutor
    targets = [ip for ip in (peers if peers is not None else tailscale_peers()) if ip and ip != own_ip]

    def probe(ip):
        try:
            data = http.get(f"http://{ip}:{port}/api/pool/info", timeout=timeout).json()
        except (requests.RequestException, ValueError):
            return None
        if not isinstance(data, dict) or not data.get("team_mode"):
            return None
        return {"url": f"http://{ip}:{port}", "ip": ip, "name": str(data.get("name") or ip)[:40],
                "members": int(data.get("active") or 0), "waiting": int(data.get("waiting") or 0)}

    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(16, len(targets))) as pool:
        masters = [m for m in pool.map(probe, targets) if m]
    return sorted(masters, key=lambda m: (-m["members"], m["name"]))


def join_defaults(panel_port: int = 8000, team_mode_here: bool = False) -> dict:
    """'Ekibe katıl' kartının varsayılanları. Master, sağ üstten 'Ekip'i seçen kişidir:
    ağdaki açık ekipler listelenir; tek ekip varsa o seçili gelir."""
    ip = local_tailscale_ip()
    masters = find_masters(ip)
    if team_mode_here:
        master = f"http://127.0.0.1:{panel_port}"  # Master bu bilgisayar
    elif masters:
        master = masters[0]["url"]
    else:
        master = f"http://{config.PANEL_TAILSCALE_IP}:8000"
    url, models = find_ollama()
    return {"device_name": device_name(), "ip": ip, "default_master": master,
            "masters": masters, "team_mode_here": team_mode_here,
            "models": models or [], "ollama_ok": models is not None, "ollama_url": url,
            "platform": _platform.system()}


def explain(exc: Exception) -> str:
    text = str(exc).lower()
    if "refused" in text:
        return "Master'a bağlanılamadı: panel kapalı ya da ekip modunda değil."
    if "timed out" in text or "timeout" in text:
        return "Master cevap vermedi: bilgisayar kapalı/uykuda ya da Tailscale bağlı değil."
    if "name or service" in text or "nodename" in text or "resolve" in text:
        return "Master adresi çözülemedi; adresi kontrol edin."
    return f"Master'a ulaşılamadı: {exc}"


class PoolWorker:
    def __init__(self, master_url: str, name: str, model: str, events=None,
                 poll_interval: float = POLL_INTERVAL, llm_factory: Optional[Callable] = None,
                 http=None, ollama_url: Optional[str] = None) -> None:
        self.master_url = master_url.rstrip("/")
        self.name = clean_name(name)
        if not self.name:
            raise ValueError("Cihaz adı boş olamaz")
        if not model:
            raise ValueError("Bir model seçilmeli")
        self.model = model
        self.agent_name = MEMBER_PREFIX + self.name
        self.events = events
        self.poll_interval = poll_interval
        self.http = http or requests.Session()
        self.agent = PoolAgent(self.agent_name, model_name=model)
        self.runner = TaskRunner(self.agent, master_url=self.master_url,
                                 llm_factory=llm_factory or ollama_llm_factory(ollama_url or config.OLLAMA_HOST))
        self.ollama_url = ollama_url or config.OLLAMA_HOST
        self.ip = None
        self._stop = threading.Event()
        self._thread = None
        self.connected = False
        self.team_mode = None
        self.error: Optional[str] = None
        self.last_contact: Optional[float] = None

    def start(self) -> None:
        self.ip = local_tailscale_ip()
        self.runner.start()
        self._thread = threading.Thread(target=self._loop, name=f"pool-{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # Havadaki son soru, ayrılma mesajından sonra ulaşıp bilgisayarı yeniden "bağlı"
        # göstermesin: önce soru döngüsünün bitmesini bekle
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=6)
        try:
            self.http.post(f"{self.master_url}/api/pool/leave", json={"name": self.name}, timeout=3)
        except requests.RequestException:
            pass
        self.runner.stop()

    def poll_once(self) -> Optional[dict]:
        busy = bool(self.agent.list_tasks())
        try:
            r = self.http.post(f"{self.master_url}/api/pool/next", json={
                "name": self.name, "model": self.model, "ip": self.ip,
                "platform": _platform.system(), "busy": busy}, timeout=5)
            data = r.json()
            if 400 <= r.status_code < 500:  # Master isteği reddetti (ör. ad başkasında)
                self.connected, self.error = False, str(data.get("error") or f"HTTP {r.status_code}")
                return None
            if r.status_code >= 500:
                raise requests.RequestException(data.get("error") or f"HTTP {r.status_code}")
        except (requests.RequestException, ValueError) as exc:
            was = self.connected
            self.connected, self.error = False, explain(exc)
            if was and self.events is not None:
                self.events.add("error", f"Ekip: {self.error}")
            return None
        if not self.connected and self.events is not None:
            self.events.add("system", f"Ekip: Master'a bağlanıldı ({self.master_url})")
        self.connected, self.last_contact = True, time.time()
        self.team_mode = data.get("team_mode")
        self.error = None if self.team_mode else data.get("message")
        task = data.get("task")
        if task:
            ack = self.agent.receive_task(task)
            if self.events is not None:
                self.events.add("assign", f"Ekip: görev alındı ({task.get('category')}): "
                                          f"{task.get('title')}", task_id=task.get("task_id"))
            if not ack.get("accepted"):
                logger.warning("Görev alınamadı: %s", ack.get("reason"))
        return task

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.poll_interval)

    def status(self) -> dict:
        tasks = self.agent.list_tasks()
        current = tasks[0] if tasks else None
        return {
            "active": not self._stop.is_set(),
            "master_url": self.master_url, "name": self.name, "agent_name": self.agent_name,
            "model": self.model, "ip": self.ip, "ollama_url": self.ollama_url,
            "connected": self.connected, "team_mode": self.team_mode, "error": self.error,
            "last_contact_seconds": round(time.time() - self.last_contact, 1) if self.last_contact else None,
            "current_task": ({"title": current.get("title"), "category": current.get("category")}
                             if current else None),
            "done": len(self.agent.list_results()),
        }
