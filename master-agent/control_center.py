"""
Kontrol merkezi: tüm sistemi tek süreçte yönetir (start.py ve web paneli için).

- Yerel worker ajanları başlatır / durdurur (agent_server.py)
- Ajanların /heartbeat adresini sürekli yoklar, durum değişikliklerini DB'ye yazar
- Panelden gelen gereksinimi böler ve gerçek HTTP ile ajanlara dağıtır (S2-05)
- Her protokol mesajını (TASK_ASSIGN, TASK_ACK, TASK_RESULT, durum değişimi)
  bir olay akışına kaydeder; panel bu akışı canlı gösterir
- S3-05: ajanlardan gelen TASK_RESULT'ı işler (handle_result) ve
  config.TASK_TIMEOUT içinde sonucu gelmeyen görevleri "failed" sayar
- S4-05: hataları sınıflandırır (failure_type), panelde "ne yapmalı" ipucu gösterir,
  görev tutan ajan art arda 3 yoklamada cevap vermezse görevi agent_offline sayar ve
  geçici hatalarda (Ollama kapalı, ajan kapandı, zaman aşımı) görevi aynı ajana
  artan beklemeyle (10, 20, 40 sn) en fazla MAX_TASK_RETRIES kez yeniden gönderir
- S4-04: her kod görevinin çıktısını, bağımlı görevler çalışmadan önce Code Review Agent'a
  inceletir; ciddi sorun varsa görevi yorumlarla kodu yazan ajana geri gönderir (code_review.py)
"""
import ipaddress
import logging
import socket
import sqlite3
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

from shared import config, protocol  # noqa: E402
from agent_client import DispatchError, HttpAgentClient  # noqa: E402
from agent_status import check_agent, update_status  # noqa: E402
from distribution import distribute, dispatch_ready, handle_result as save_and_dispatch_ready  # noqa: E402
from db_writer import _fail_dependents, save_details, save_task_result  # noqa: E402
import code_review  # noqa: E402
from task_breakdown import break_down  # noqa: E402
from build_plan import load_plan, make_plan, save_plan  # noqa: E402
from plan_parts import BUILD_MODES  # noqa: E402
from agent_server import WorkerAgent, make_server  # noqa: E402
from result_receiver import ResultError, expire_overdue, receive_result  # noqa: E402
from task_runner import TaskRunner, load_role, ollama_llm_factory  # noqa: E402
from project_writer import (collect_files, project_dir, project_files, project_zip,  # noqa: E402
                            write_project)
from progress import _files as _output_files, requirement_progress  # noqa: E402
from failure_types import (AGENT_OFFLINE, TIMEOUT, can_reassign, classify_failure,  # noqa: E402
                           hint_for, is_transient)
from failure_tracking import (OfflineTracker, due_retries, fail_offline, holding_tasks,  # noqa: E402
                              mark_failure_type, mark_retry_sent, reassignments_used,
                              retries_used, schedule_reassign, schedule_retry, tried_agents)
from retry import backoff_delay  # noqa: E402
from migrate_failure_type import add_failure_type  # noqa: E402
from migrate_reassign import add_reassign_columns  # noqa: E402
from agent_registry import load_worker_agents  # noqa: E402
from agent_selector import select_fallback  # noqa: E402
from loop_guard import GuardDecision, check_recovery_allowed  # noqa: E402
from team_pool import MEMBER_PREFIX, POOL_AGENT, TeamPool, clean_name, is_pool_agent  # noqa: E402

logger = logging.getLogger(__name__)

LOCAL_HOSTS = ("localhost", "127.0.0.1")
WORKER_CATEGORIES = protocol.WORKER_CATEGORIES  # S4-02: integration dahil 5 kategori
NETWORK_MODES = ("local", "tailscale", "team")
TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")
TEST_FILE, APP_FILE = "testing/test_app.py", "backend/app.py"  # S4-03: testleri tekrar çalıştır


def _assigned_models() -> dict:
    """Sprint 2'de ajanlara atanan modeller; DB'de model yoksa (puanlar yüklenmemişse) kullanılır."""
    db_dir = ROOT / "worker-agents" / "database-agent" / "db"
    if str(db_dir) not in sys.path:
        sys.path.insert(0, str(db_dir))
    try:
        from import_model_scores import AGENT_MODELS
    except ImportError:
        return {}
    return AGENT_MODELS


def _in_tailscale_range(ip) -> bool:
    try:
        return ipaddress.ip_address(str(ip).strip()) in TAILSCALE_RANGE
    except ValueError:
        return False


def _udp_tailscale_ip() -> Optional[str]:
    """Tailscale'in sabit adresine (100.100.100.100) giden UDP soketinin yerel adresi,
    işletim sisteminin o yol için seçtiği arayüzün IP'sidir. connect() paket göndermez.
    Linux/Windows'ta çalışır; macOS'taki Tailscale uygulamasında genellikle Wi-Fi
    adresini verir, o yüzden aşağıdaki yollar da denenir."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("100.100.100.100", 53))
            ip = sock.getsockname()[0]
    except OSError:
        return None
    return ip if _in_tailscale_range(ip) else None


def _interface_tailscale_ip() -> Optional[str]:
    """Ağ arayüzlerinde 100.64.0.0/10 aralığındaki adres (macOS/Linux: ifconfig, ip)."""
    import re
    import subprocess
    for cmd in (["ifconfig"], ["ip", "-4", "-o", "addr"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for ip in re.findall(r"inet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", out):
            if _in_tailscale_range(ip):
                return ip
    return None


def _cli_tailscale_ip() -> Optional[str]:
    try:
        import join
        return join.tailscale_ip(join.tailscale_cli(join.is_wsl()))
    except Exception:  # noqa: BLE001
        return None


_ts_cache = {"at": 0.0, "ip": None}


def detect_tailscale_ip() -> Optional[str]:
    """Bu bilgisayarın Tailscale IP'si; Tailscale bağlı değilse None.
    Sırayla: UDP yolu, ağ arayüzleri, tailscale komutu. Arayüz/komut yolları süreç
    çalıştırdığı için sonuç 30 sn saklanır (panel durumu birkaç saniyede bir sorar)."""
    ip = _udp_tailscale_ip()
    if ip:
        return ip
    now = time.monotonic()
    if _ts_cache["at"] and now - _ts_cache["at"] < 30:
        return _ts_cache["ip"]
    ip = _interface_tailscale_ip() or _cli_tailscale_ip()
    _ts_cache.update(at=now, ip=ip)
    return ip


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class EventLog:
    """Panelin gösterdiği olay akışı (son 300 olay, thread-safe)."""

    def __init__(self, maxlen: int = 300) -> None:
        self._events = deque(maxlen=maxlen)
        self._next_id = 1
        self._lock = threading.Lock()

    def add(self, kind: str, message: str, agent: Optional[str] = None, **detail) -> dict:
        with self._lock:
            event = {"id": self._next_id, "time": _now(), "kind": kind,
                     "agent": agent, "message": message, "detail": detail}
            self._next_id += 1
            self._events.append(event)
        return event

    def since(self, after: int = 0) -> list[dict]:
        with self._lock:
            return [e for e in self._events if e["id"] > after]


class LocalAgent:
    """Bu bilgisayarda çalışan bir worker ajan sunucusu ve görev çalıştırıcısı (S3-05)."""

    def __init__(self, name: str, category: str, model: Optional[str], url: str,
                 master_url: Optional[str] = None) -> None:
        self.name, self.category, self.model, self.url = name, category, model, url
        self.master_url = master_url
        self.port = urlparse(url).port
        self.agent: Optional[WorkerAgent] = None
        self.server = None
        self.runner: Optional[TaskRunner] = None

    @property
    def running(self) -> bool:
        return self.server is not None

    def start(self) -> None:
        if self.running:
            return
        self.agent = WorkerAgent(self.name, self.category, model_name=self.model)
        self.server = make_server(self.agent, "0.0.0.0", self.port)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        # Sonuçlar diğer bilgisayarlardaki ajanlarla aynı yoldan, HTTP ile gelir
        self.runner = TaskRunner(self.agent, master_url=self.master_url,
                                 llm_factory=ollama_llm_factory(config.OLLAMA_HOST))
        self.runner.start()

    def stop(self) -> None:
        if not self.running:
            return
        if self.runner:
            self.runner.stop()
            self.runner = None
        self.server.shutdown()
        self.server.server_close()
        self.server = None
        self.agent = None

    def queue_size(self) -> int:
        return len(self.agent.list_tasks()) if self.agent else 0


class _LoggingClient(HttpAgentClient):
    """HttpAgentClient + her mesajı olay akışına yazar."""

    def __init__(self, events: EventLog, *args, pool_assign: Optional[Callable] = None,
                 **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.events = events
        self.pool_assign = pool_assign

    def send(self, target_agent: str, payload: dict) -> bool:
        if target_agent == POOL_AGENT and self.pool_assign is not None:
            # Ekip modu: görevi o an boşta olan bilgisayara ver (yoksa sıraya koy)
            return self.pool_assign(self.build_message(payload))
        title = payload.get("title") or payload.get("task_type")
        self.events.add("assign", f"TASK_ASSIGN → {target_agent}: {title}", agent=target_agent,
                        category=payload.get("task_type"), task_id=payload.get("task_id"))
        try:
            ok = super().send(target_agent, payload)
        except DispatchError as exc:
            self.events.add("reject", f"TASK_ACK ← {target_agent}: {exc}", agent=target_agent)
            raise
        self.events.add("ack", f"TASK_ACK ← {target_agent}: kabul edildi (202)", agent=target_agent)
        return ok


def _master_host() -> str:
    """Planı yapan Master'ın Ollama adresi (OLLAMA_MASTER_HOST verilmişse o, yoksa bu bilgisayar)."""
    return getattr(config, "MASTER_OLLAMA_HOST", None) or config.OLLAMA_HOST


class ControlCenter:
    def __init__(self, db_path: Path, endpoints: Optional[dict] = None,
                 poll_interval: float = 2.0, llm_factory: Optional[Callable] = None,
                 master_url: Optional[str] = None,
                 task_timeout: Optional[float] = None,
                 network: Optional[str] = None,
                 network_endpoints: Optional[dict] = None,
                 projects_dir: Optional[Path] = None,
                 model_override: Optional[str] = None,
                 github=None) -> None:
        """master_url : yerel ajanların TASK_RESULT göndereceği panel adresi
                        (ör. http://127.0.0.1:8000); start.py verir.
        task_timeout : sonucu bu kadar saniyede gelmeyen görev "failed" olur
                        (varsayılan config.TASK_TIMEOUT).
        network      : "local" (hepsi bu bilgisayarda) ya da "tailscale" (ajanlar ekip
                        arkadaşlarının bilgisayarında); panelden değiştirilebilir.
        network_endpoints : mod -> ajan adresleri (varsayılan config'teki iki liste).
        projects_dir : üretilen projelerin yazıldığı klasör (varsayılan config.PROJECTS_DIR).
        github       : GitHubSession (panelden giriş ve "GitHub'a gönder"); start.py verir."""
        self.db_path = Path(db_path)
        self.master_url = master_url
        self.task_timeout = task_timeout if task_timeout is not None else config.TASK_TIMEOUT
        self.build_mode = getattr(config, "BUILD_MODE", "tek")  # son yapımın biçimi (Sprint 5)
        self.network_endpoints = dict(network_endpoints or {
            "local": config.AGENT_ENDPOINTS, "tailscale": config.TAILSCALE_ENDPOINTS})
        self.network_endpoints.setdefault("team", {})  # ekip modunda sabit ajan yok
        if network is None:
            network = "tailscale" if endpoints is not None and \
                dict(endpoints) == dict(self.network_endpoints["tailscale"]) else "local"
        self.network = network
        self.endpoints = dict(endpoints if endpoints is not None else self.network_endpoints[network])
        # Tailscale modunda panelin Tailscale IP'sinde de dinlemesi için açılan ek
        # sunucular (requirements-service/server.py yönetir)
        self.extra_listeners: dict = {}
        self.listener_error: Optional[str] = None  # Tailscale adresinde açılamadıysa sebebi
        # start.py --model: yerel ajanların hepsi bu modeli kullanır (tek bilgisayarda modeller
        # arasında yükleme beklemesi olmaz, eksik model sorunu olmaz)
        self.model_override = model_override
        # ekip modu: görevin (wire id) sonucu kabul edilen bilgisayar; görev yeniden
        # gönderilince (inceleme düzeltmesi, yeniden deneme) silinir
        self._pool_delivered: dict = {}
        self.projects_dir = Path(projects_dir) if projects_dir else config.PROJECTS_DIR
        self.github = github
        # Ekip modu: "Ekibe katıl" ile eklenen bilgisayarlar (team_pool.py)
        self.max_pool_reclaims = getattr(config, "MAX_POOL_RECLAIMS", 2)
        self.pool = TeamPool(
            on_event=lambda kind, msg, **kw: self.events.add(kind, msg, **kw),
            max_reclaims=self.max_pool_reclaims,
        )
        self._unsynced: dict = {}          # task_id -> bilgisayar (DB'ye yazılacak atamalar)
        self._sync_lock = threading.Lock()
        # Bu panelin kendisi bir ekibe katıldıysa (pool_worker.py)
        self.pool_worker = None
        self.raif_worker = None   # ekip modunda RAIF DGX üyesi (sync_raif_member)
        self.poll_interval = poll_interval
        self.events = EventLog()
        self.local: dict[str, LocalAgent] = {}
        self.status: dict[str, str] = {}
        self.last_seen: dict[str, str] = {}
        self._llm_factory = llm_factory
        self._run_lock = threading.Lock()
        # S3-05 + S3-07: her gereksinimin gönderim istemcisi (LLM modu context'inde);
        # bağımlı görevler sonuç gelince aynı istemciyle gönderilir
        self._clients: dict = {}
        # S3-05: dağıtım sürerken (görevler DB'ye yazılmadan) gelen sonuçlar
        self._early_lock = threading.Lock()
        self._distributing = 0  # sürmekte olan dağıtım sayısı (run + bağımlı görev gönderimi)
        self._early_results: list[dict] = []
        # S4-02: sonuçlar sırayla işlenir. Görev "done" yapılması (receive_result) ile çıktının
        # kaydedilmesi (task_results) ayrı adımlar; iki sonuç aynı anda işlenirse biri diğerinin
        # görevini "done" görüp çıktısı kaydedilmeden bağımlı görevi (ör. frontend + testing'i
        # bekleyen integration) eksik dosyalarla gönderebilirdi. RLock: erken gelen sonuçlar
        # aynı thread'de yeniden _record_result'a girer.
        self._result_lock = threading.RLock()
        self._stop = threading.Event()
        self._poller: Optional[threading.Thread] = None
        # S4-05: görev tutan ajan art arda 3 yoklamada çevrimdışıysa kayıp sayılır
        self.offline_tracker = OfflineTracker(threshold=3)
        self.max_retries = getattr(config, "MAX_TASK_RETRIES", 3)
        self.retry_backoff = getattr(config, "RETRY_BACKOFF_SECONDS", 10)
        # S4-06: başarısız görevi en uygun ikinci ajana yeniden atama + Loop Guard
        self.max_reassignments = getattr(config, "MAX_REASSIGNMENTS", 2)
        self.allow_cross_category = getattr(config, "ALLOW_CROSS_CATEGORY_REASSIGN", True)
        self.min_fallback_score = getattr(config, "MIN_FALLBACK_SCORE", 0)
        self.max_total_attempts = getattr(config, "MAX_TOTAL_TASK_ATTEMPTS", 6)
        self.max_same_failure = getattr(config, "MAX_CONSECUTIVE_SAME_FAILURE", 4)
        # S4-04: kod incelemesi (her kod görevi bağımlıları çalışmadan önce incelenir)
        self.review_rounds = getattr(config, "REVIEW_MAX_ROUNDS", 2)
        self.review_timeout = getattr(config, "REVIEW_TIMEOUT", 600)
        if self.db_path.exists():  # eski veritabanında S4-04/S4-05/S4-06 sütunları yoksa ekle
            with self._connect() as conn:
                add_failure_type(conn)
                add_reassign_columns(conn)
                code_review.ensure_table(conn)  # S4-04: code_reviews tablosu

    # ---------- veritabanı ----------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _agent_rows(self) -> dict:
        with self._connect() as conn:
            rows = conn.execute("SELECT agent_name, category, model_name FROM agents").fetchall()
        return {name: (category, model) for name, category, model in rows}

    # ---------- ajanlar ----------
    PREFERRED_MODELS = ("qwen2.5-coder:7b", "gemma3:4b", "qwen2.5:7b", "qwen3.5:4b")

    def _installed_models(self) -> Optional[list]:  # noqa: D401
        """Bu bilgisayarın Ollama'sındaki modeller (10 sn önbellek); Ollama kapalıysa None."""
        cached = getattr(self, "_models_cache", None)
        if cached and time.monotonic() - cached[0] < 10:
            return cached[1]
        try:
            import pool_worker
            models = pool_worker.ollama_models(config.OLLAMA_HOST)
        except Exception:  # noqa: BLE001
            models = None
        self._models_cache = (time.monotonic(), models)
        return models

    def _usable_model(self, model: Optional[str], who: str) -> Optional[str]:
        """Model bu bilgisayarda yüklü değilse yüklü bir modele düşer ve olay akışına yazar
        (tek bilgisayarda çalışırken 'model yok' yüzünden adım düşmesin). Ollama kapalıysa
        ya da hiç model yoksa olduğu gibi bırakır."""
        installed = self._installed_models()
        if not model or not installed:
            return model
        base = model.replace(" (no-think)", "")
        names = {m: m for m in installed}
        names.update({m[:-len(":latest")]: m for m in installed if m.endswith(":latest")})
        if base in names:
            return names[base]
        choice = next((m for m in (self.model_override,) + self.PREFERRED_MODELS
                       if m and m in names), installed[0])
        self.events.add("system", f"{who}: {base} bu bilgisayarda yüklü değil, {names.get(choice, choice)} "
                                  f"kullanılıyor (indirmek için: ollama pull {base})", agent=who)
        return names.get(choice, choice)

    def start_local_agents(self) -> list[str]:
        """AGENT_ENDPOINTS'te adresi localhost olan ajanları bu bilgisayarda başlatır.
        Başka bilgisayardaki (Tailscale) ajanlara dokunmaz, sadece yoklar."""
        info = self._agent_rows()
        started = []
        for name, url in self.endpoints.items():
            if name in self.local and self.local[name].running:
                continue  # mod değişirken zaten çalışan yerel ajan
            if urlparse(url).hostname not in LOCAL_HOSTS:
                self.events.add("system", f"{name} uzak ajan olarak izleniyor ({url})", agent=name)
                continue
            category, model = info.get(name, (None, None))
            if category not in WORKER_CATEGORIES:
                continue
            model = self._usable_model(self.model_override or model, name)
            local = LocalAgent(name, category, model, url, master_url=self.master_url)
            try:
                local.start()
            except OSError as exc:
                self.events.add("error", f"{name} başlatılamadı, port {local.port} kullanımda ({exc})",
                                agent=name)
                continue
            self.local[name] = local
            started.append(name)
            self.events.add("system", f"{name} ({category}) başlatıldı: {url}", agent=name)
        return started

    def set_power(self, name: str, on: bool) -> dict:
        local = self.local.get(name)
        if local is None:
            raise KeyError(f"{name} bu bilgisayarda çalışan bir ajan değil")
        if on:
            local.start()
            self.events.add("system", f"{name} açıldı", agent=name)
        else:
            local.stop()
            self.events.add("system", f"{name} kapatıldı", agent=name)
        self.poll_once()
        return self.agent_runtime(name)

    def agent_runtime(self, name: str) -> dict:
        local = self.local.get(name)
        info = {
            "managed": local is not None,
            "running": local.running if local else None,
            "queue": local.queue_size() if local else None,
            "endpoint": self.endpoints.get(name),
            "last_heartbeat": self.last_seen.get(name),
        }
        if local is not None:
            # Elindeki görev ajanın gerçek kuyruğundan gelir; DB'deki eski kayıtlar
            # (önceki çalıştırmalardan kalan in_progress görevler) yanıltmasın.
            tasks = local.agent.list_tasks() if local.agent else []
            info["current_task"] = tasks[0]["task_id"] if tasks else None
        return info

    # ---------- ekip modu: katılan bilgisayarlar ----------
    def _ensure_pool_agent(self, conn) -> None:
        """Görevlerin atandığı sanal 'ekip' ajanı (agents tablosunda bir satır olmalı)."""
        conn.execute("INSERT OR IGNORE INTO agents (agent_name, category, status, model_name) "
                     "VALUES (?, 'master', 'online', 'ekip')", (POOL_AGENT,))

    def _emit_pool_reassign(self, message: dict, member: str) -> None:
        reassigned_from = (message.get("context") or {}).get("reassigned_from")
        if not reassigned_from:
            return
        to_agent = MEMBER_PREFIX + member
        self.events.add(
            "reassign",
            f"{message.get('category')} görevi {reassigned_from}'den {to_agent}'a aktarıldı",
            agent=to_agent, from_agent=reassigned_from, to_agent=to_agent,
            task_id=message.get("task_id"),
        )

    def _pool_assign(self, message: dict) -> bool:
        """'ekip' ajanına gelen görevi o an boşta olan bilgisayara verir; yoksa sıraya koyar.
        Bilgisayar görevi bir sonraki sorusunda (/api/pool/next) alır."""
        self._pool_delivered.pop(str(message.get("task_id") or ""), None)  # yeni gönderim
        title = message.get("title") or message.get("category")
        member = self.pool.assign(message)
        if member:
            self.events.add("assign", f"TASK_ASSIGN → {MEMBER_PREFIX}{member}: {title}",
                            agent=MEMBER_PREFIX + member, category=message.get("category"),
                            task_id=message.get("task_id"))
            self._emit_pool_reassign(message, member)
            self._unsynced[message["task_id"]] = member
        else:
            self.events.add("assign", f"{title}: ekipte boşta bilgisayar yok, görev sırada bekliyor",
                            category=message.get("category"), task_id=message.get("task_id"))
        return True

    def _sync_pool_routing(self) -> None:
        """Görevi alan bilgisayarı task_routing'e yazar (gösterim ve sonuç kontrolü için).
        Görev satırı henüz yoksa (dağıtım sürüyor) sonraki çağrıda tekrar denenir."""
        if not self._unsynced:
            return
        with self._sync_lock, self._connect() as conn:
            for task_id, member in list(self._unsynced.items()):
                row = conn.execute("SELECT id, category FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
                if row is None:
                    continue
                name = MEMBER_PREFIX + member
                info = next((m for m in self.pool.snapshot()["members"] if m["name"] == member), {})
                existing = conn.execute("SELECT id FROM agents WHERE agent_name = ?", (name,)).fetchone()
                if existing:
                    agent_id = existing[0]
                    conn.execute("UPDATE agents SET model_name = ? WHERE id = ?", (info.get("model"), agent_id))
                else:
                    agent_id = conn.execute(
                        "INSERT INTO agents (agent_name, category, status, model_name) VALUES (?, ?, 'online', ?)",
                        (name, row[1], info.get("model"))).lastrowid
                conn.execute("UPDATE task_routing SET agent_id = ? WHERE id = "
                             "(SELECT MAX(id) FROM task_routing WHERE task_id = ?)", (agent_id, row[0]))
                self._unsynced.pop(task_id, None)
            conn.commit()

    def pool_next(self, name: str, model: str, ip: Optional[str] = None,
                  platform: Optional[str] = None, busy: Optional[bool] = None,
                  kinds: Optional[list] = None, prefer: Optional[list] = None) -> dict:
        """Katılan bilgisayar soruyor: 'bana iş var mı?'. Aynı zamanda varlık sinyalidir."""
        if self.network != "team":
            return {"team_mode": False, "task": None,
                    "message": "Master ekip modunda değil; panelde sağ üstten 'Ekip' seçilmeli."}
        member = self.pool.touch(name, model, ip=ip, platform=platform, kinds=kinds, prefer=prefer)
        payload, from_queue = self.pool.next_for(member["name"], busy=busy)
        if payload is not None and from_queue:
            self.events.add("assign", f"TASK_ASSIGN → {MEMBER_PREFIX}{member['name']}: "
                                      f"{payload.get('title') or payload.get('category')} (sıradan)",
                            agent=MEMBER_PREFIX + member["name"], category=payload.get("category"),
                            task_id=payload.get("task_id"))
            self._emit_pool_reassign(payload, member["name"])
            self._unsynced[payload["task_id"]] = member["name"]
            self._sync_pool_routing()
        return {"team_mode": True, "name": member["name"], "agent_name": MEMBER_PREFIX + member["name"],
                "task": payload}

    def pool_info(self) -> dict:
        """GET /api/pool/info: ağdaki 'Ekibe katıl' kartları açık ekipleri bununla bulur."""
        snap = self.pool.snapshot() if self.network == "team" else {"active": 0, "waiting": 0}
        return {"team_mode": self.network == "team",
                "name": socket.gethostname().split(".")[0].lower(),
                "active": snap["active"], "waiting": snap["waiting"]}

    def pool_leave(self, name: str) -> None:
        self.pool.leave(name)

    def pool_giveback(self, name: str, task_id: str, reason: str = "") -> bool:
        """Üye görevi yapamadı (RAIF işi başarısız): görev ekipteki başka bilgisayara gider."""
        return self.pool.give_back(name, task_id, reason)

    # ---------- RAIF DGX ekip üyesi (raif_worker.py) ----------
    def sync_raif_member(self) -> None:
        """Ekip modunda ve shared/raif_local.json varsa RAIF DGX ekibe katılır (backend gibi
        büyük işleri o yapar); değilse durdurulur. RAIF'e ulaşılamazsa üye kendiliğinden
        katılmaz, sistem eskisi gibi akar."""
        conf = None
        if self.network == "team":
            try:
                import raif_client
                conf = raif_client.settings()
            except ImportError:
                conf = None
        if conf and conf.get("tasks"):
            if self.raif_worker is None or not self.raif_worker.running:
                from raif_worker import RaifWorker
                self.raif_worker = RaifWorker(self, conf)
                self.raif_worker.start()
                self.events.add("system", f"RAIF DGX ekip üyesi açıldı ({conf['model']}; "
                                          f"üstlendiği görevler: {', '.join(conf['tasks'])})")
        elif self.raif_worker is not None:
            self.raif_worker.stop()
            self.raif_worker = None

    # ---------- bu panelin ekibe katılması (pool_worker.py) ----------
    def join_status(self, refresh: bool = False) -> dict:
        """'Ekibe katıl' kartı: IP, cihaz adı, Ollama modelleri (20 sn önbellek) + durum."""
        import pool_worker
        cached = getattr(self, "_join_defaults", None)
        if refresh or cached is None or time.monotonic() - cached[0] > 20:
            port = (urlparse(self.master_url).port if self.master_url else None) or 8000
            cached = self._join_defaults = (time.monotonic(), pool_worker.join_defaults(
                port, team_mode_here=self.network == "team"))
        status = self.pool_worker.status() if self.pool_worker else {"active": False}
        return {**cached[1], **status}

    def join_team(self, master_url: str, name: str, model: str) -> dict:
        from pool_worker import PoolWorker
        defaults = self.join_status()  # Ollama'nın bulunduğu adres (WSL'de Windows olabilir)
        worker = PoolWorker(master_url, name, model, events=self.events,
                            ollama_url=defaults.get("ollama_url"))  # ValueError: eksik bilgi
        if self.pool_worker is not None:
            self.pool_worker.stop()
        self.pool_worker = worker
        self.pool_worker.start()
        self.events.add("system", f"Bu bilgisayar ekibe katıldı: {self.pool_worker.agent_name} "
                                  f"({model}) → {master_url}")
        return self.join_status()

    def leave_team(self) -> dict:
        if self.pool_worker is not None:
            self.pool_worker.stop()
            self.events.add("system", "Bu bilgisayar ekipten ayrıldı")
            self.pool_worker = None
        return self.join_status()

    # ---------- ağ modu (yerel / Tailscale) ----------
    def _build_in_progress(self) -> bool:
        if self._distributing:
            return True
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('pending', 'in_progress')"
                               ).fetchone()
        return bool(row and row[0])

    def set_network(self, mode: str) -> dict:
        """Ajanların nerede çalıştığını değiştirir. Artık uzakta olan yerel ajanlar
        durdurulur, yerelde olması gerekenler başlatılır; sonra hepsi yoklanır."""
        if mode not in NETWORK_MODES:
            raise ValueError(f"Bilinmeyen ağ modu: {mode} (local, team ya da tailscale)")
        if mode == self.network:
            return self.network_info()
        if self._build_in_progress():
            raise RuntimeError("Yapım sürerken ağ değiştirilemez. Bitmesini bekleyin "
                               "ya da Demo'yu sıfırlayın.")
        new = dict(self.network_endpoints[mode])
        for name in list(self.local):
            if urlparse(new.get(name, "")).hostname not in LOCAL_HOSTS:
                self.local.pop(name).stop()
                self.events.add("system", f"{name} bu bilgisayarda durduruldu "
                                          f"(artık {new.get(name)})", agent=name)
        changed = [n for n in set(self.endpoints) | set(new) if self.endpoints.get(n) != new.get(n)]
        self.endpoints = new
        self._clients = {}  # eski adreslerle gönderen istemciler kullanılmasın
        for name in changed:
            self.status.pop(name, None)
            self.last_seen.pop(name, None)
        self._join_defaults = None  # "Ekibe katıl": bu bilgisayar Master mı, değişti
        dropped = [n for n in changed if n not in new]  # ör. ekip modunda sabit ajan yok
        if dropped:
            with self._connect() as conn:
                for name in dropped:
                    update_status(conn, name, "offline")
        self.network = mode
        label = {"tailscale": "Tailscale (sabit ajan adresleri)",
                 "team": "Ekip (katılan bilgisayarlar)"}.get(mode, "Yerel (bu bilgisayar)")
        self.events.add("system", f"Ağ modu: {label}")
        self.start_local_agents()
        self.sync_raif_member()
        self.poll_once()
        return self.network_info()

    def network_info(self, panel_port: Optional[int] = None) -> dict:
        """Panelde gösterilecek ağ bilgisi ve uzak ajan sahiplerinin çalıştıracağı komutlar."""
        port = panel_port or (urlparse(self.master_url).port if self.master_url else None) or 8000
        detected = detect_tailscale_ip()
        ip = detected or config.PANEL_TAILSCALE_IP
        panel_url = f"http://{ip}:{port}"
        rows = self._agent_rows()
        agents = []
        for name, url in self.network_endpoints["tailscale"].items():
            category, model = rows.get(name, (None, None))
            model = model or _assigned_models().get(name)
            remote = urlparse(url).hostname not in LOCAL_HOSTS
            agents.append({
                "agent_name": name, "category": category, "model": model,
                "endpoint": url, "remote": remote,
                "command": (f"python3 worker-agents/common/agent_server.py --name {name} "
                            f"--category {category} --port {urlparse(url).port} "
                            f"--model {model} --master-url {panel_url}") if remote else None,
            })
        return {
            "mode": self.network,
            "modes": ["local", "team"] + (["tailscale"] if self.network == "tailscale" else []),
            "pool": self.pool.snapshot(),
            "tailscale_ip": detected,
            "device_name": socket.gethostname().split(".")[0].lower(),
            "configured_ip": config.PANEL_TAILSCALE_IP,
            "panel_url": panel_url,
            "agents": agents,
        }

    def clear_queues(self) -> int:
        cleared = 0
        for local in self.local.values():
            if local.agent:
                cleared += local.agent.clear()
        return cleared

    # ---------- heartbeat ----------
    def poll_once(self) -> dict:
        with self._connect() as conn:
            # Master Agent bu sürecin kendisi: çalıştığımız sürece çevrimiçi
            masters = [r[0] for r in conn.execute("SELECT agent_name FROM agents WHERE category = 'master'")]
            for name in masters:
                if self.status.get(name) != "online":
                    update_status(conn, name, "online")
                    self.status[name] = "online"
                self.last_seen[name] = _now()
            for name, url in self.endpoints.items():
                status = check_agent(url, timeout=1.5)
                previous = self.status.get(name)
                if status != "offline":
                    self.last_seen[name] = _now()
                if status != previous:
                    update_status(conn, name, status)
                    self.status[name] = status
                    label = {"online": "çevrimiçi", "busy": "meşgul", "offline": "çevrimdışı"}[status]
                    self.events.add("status", f"HEARTBEAT {name}: {label}", agent=name, status=status)
        self.check_lost_agents()
        self.check_exhausted_reclaims()
        return dict(self.status)

    # ---------- S4-05: hata türü ve ipucu ----------
    def _hint(self, failure_type: str, agent: Optional[str]) -> str:
        """Paneldeki "ne yapmalı" cümlesi; ajan adı ve modeliyle (ör. ollama pull gemma3:4b)."""
        text = hint_for(failure_type)
        model = self._agent_rows().get(agent, (None, None))[1] if agent else None
        if model:
            text = text.replace("<model>", model)
        if agent:
            text = text.replace("ajanın bilgisayarında", f"{agent} bilgisayarında")
        return text

    def _record_failure_type(self, conn, task_row: int, failure_type: str, agent: Optional[str]) -> str:
        """Hata türünü task_routing ve task_results'a yazar; hata mesajının başına
        [tür] ve sonuna ipucu ekler (panel bu mesajı adımın altında gösterir)."""
        hint = self._hint(failure_type, agent)
        mark_failure_type(conn, task_row, failure_type)
        conn.execute(
            """UPDATE task_routing SET error_message = '[' || ? || '] ' ||
                      COALESCE(error_message, '') || ' — ' || ?
               WHERE id = (SELECT MAX(id) FROM task_routing WHERE task_id = ?)""",
            (failure_type, hint, task_row))
        try:
            conn.execute(
                """UPDATE task_results SET failure_type = ?,
                          error_message = '[' || ? || '] ' || COALESCE(error_message, '') || ' — ' || ?
                   WHERE id = (SELECT MAX(id) FROM task_results WHERE task_id = ?)""",
                (failure_type, failure_type, hint, task_row))
        except sqlite3.OperationalError:  # task_results'ta failure_type sütunu yoksa
            pass
        return hint

    def _fail_rework_if_active(self, conn, task_row: int, error: str, agent_name: str,
                               category: str, task_id: str) -> Optional[dict]:
        """Code review düzeltmesi sürerken ajan kaybolur/zaman aşımına uğrarsa S4-06'ya
        düşmeden incelenmiş önceki sürümü kabul eder (review ↔ reassign döngüsünü önler)."""
        if not code_review.table_exists(conn):
            return None
        review = code_review.rework_in_progress(conn, task_row)
        if review is None:
            return None
        code_review.set_rework(conn, review["review_id"], "failed", error)
        conn.execute(
            "UPDATE code_reviews SET status = 'accepted_with_issues' WHERE review_id = ?",
            (review["review_id"],),
        )
        conn.execute(
            "UPDATE task_routing SET error_message = NULL WHERE id = "
            "(SELECT MAX(id) FROM task_routing WHERE task_id = ?)",
            (task_row,),
        )
        return {
            "task_row": task_row,
            "requirement_id": review["requirement_id"],
            "category": category,
            "agent_name": agent_name,
            "task_id": task_id,
            "error": error,
        }

    def check_exhausted_reclaims(self) -> list[dict]:
        """TeamPool._reclaim() sınırı aşılmış görevleri failed yapar ve bağımlıları durdurur."""
        exhausted = self.pool.drain_exhausted_reclaims()
        if not exhausted:
            return []
        handled = []
        for item in exhausted:
            task_id = item.get("task_id")
            if not task_id:
                continue
            blocked, category, agent_name, hint = [], item.get("category") or "task", item.get("agent_name"), ""
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT id, category, status FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if row is None:
                    continue
                task_row, category, status = row
                if status not in ("pending", "in_progress"):
                    continue
                err = (
                    f"Ekip modunda maksimum geri alma sınırı aşıldı "
                    f"({item['reclaim_count']}/{item['max_reclaims']})"
                )
                conn.execute("UPDATE tasks SET status = 'failed' WHERE id = ?", (task_row,))
                conn.execute(
                    "UPDATE task_routing SET dispatch_status = 'failed', error_message = ? "
                    "WHERE id = (SELECT MAX(id) FROM task_routing WHERE task_id = ?)",
                    (err, task_row),
                )
                hint = self._record_failure_type(conn, task_row, AGENT_OFFLINE, agent_name)
                blocked = _fail_dependents(conn, task_row)
                conn.commit()
            self.pool.cancel(task_id)
            guard = GuardDecision(
                allowed=False,
                code="max_pool_reclaims",
                reason=(
                    f"Ekip modunda görev makineden en fazla {item['max_reclaims']} kez geri "
                    "alınabilir; döngü koruması görevi durdurdu"
                ),
                details={"reclaim_count": item["reclaim_count"], "max_reclaims": item["max_reclaims"]},
            )
            self._report_failure(category, AGENT_OFFLINE, hint, None, blocked, agent_name, task_id, guard=guard)
            self._finalize_conflicts_for_task(task_id)
            handled.append({**item, "blocked": blocked, "guard": guard})
        return handled

    def check_lost_agents(self) -> list[dict]:
        """Görev tutan ajan art arda 3 yoklamada çevrimdışıysa zaman aşımını (15 dk)
        beklemeden görevi agent_offline sayar; bağımlıları da failed olur (S3-07)."""
        with self._connect() as conn:
            # S4-04: incelemesi süren görevin sonucu zaten geldi; ajan kapansa da görev kaybolmaz
            under_review = code_review.open_review_task_rows(conn)
            holding = [h for h in holding_tasks(conn) if h["task_row"] not in under_review]
            lost = self.offline_tracker.observe(self.status, {h["agent_name"] for h in holding})
            # Yanlış alarm olmasın: yoklama 1,5 sn'de zaman aşımına uğrar ve Windows'ta
            # "localhost" isteği bazen ~2 sn sürer. Kayıp ilan etmeden önce uzun süreli
            # bir heartbeat daha denenir; ajan cevap verirse kayıp sayılmaz.
            lost = [name for name in lost
                    if check_agent(self.endpoints.get(name, ""), timeout=5) == "offline"]
            if not lost:
                return []
            failed = fail_offline(conn, holding, lost)
            for item in failed:
                rework = self._fail_rework_if_active(
                    conn, item["task_row"], item["error"], item["agent_name"],
                    item["category"], item["task_id"],
                )
                if rework is not None:
                    item["rework_fallback"] = rework
                    item["recovery"] = {"kind": "rework_fallback"}
                    item["retry"] = None
                    item["reassign"] = None
                    item["blocked"] = []
                    continue
                item["hint"] = self._record_failure_type(conn, item["task_row"], AGENT_OFFLINE,
                                                         item["agent_name"])
                rec, guard = self._plan_recovery_guarded(conn, item["task_row"], AGENT_OFFLINE,
                                                         item["agent_name"], error=item["error"])
                item["recovery"] = rec
                item["guard"] = guard
                item["retry"] = rec if (rec and rec["kind"] == "retry") else None
                item["reassign"] = rec if (rec and rec["kind"] == "reassign") else None
                item["blocked"] = [] if rec else _fail_dependents(conn, item["task_row"])
            conn.commit()
        dispatched = []
        for item in failed:
            rw = item.get("rework_fallback")
            if rw is not None:
                self.events.add(
                    "error",
                    f"{rw['category']} düzeltmesi başarısız ({rw['error']}); "
                    f"incelenen önceki sürüm kullanılıyor, sorunlar review/{rw['category']}.md raporunda",
                    agent=rw["agent_name"], task_id=rw["task_id"],
                )
                dispatched.extend(self._accept_after_review(rw["task_row"], rw["requirement_id"]))
                continue
            self._report_failure(item["category"], AGENT_OFFLINE, item["hint"], item["recovery"],
                                 item["blocked"], item["agent_name"], item["task_id"],
                                 guard=item.get("guard"))
        for item in failed:
            if not item.get("recovery"):
                self._finalize_conflicts_for_task(item["task_id"])
        if any(item.get("reassign") for item in failed) or any(d.get("reassigned") for d in dispatched):
            self.process_retries()
        return failed

    def _finalize_conflicts_for_task(self, task_id):
        from conflict_resolution import finalize_if_stopped
        with self._connect() as conn:
            row = conn.execute("SELECT requirement_id FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            changed = bool(row) and finalize_if_stopped(conn, row[0])
        if changed:
            self._write_project(row[0])

    # ---------- S4-05 + S4-06: yeniden deneme ve yeniden atama ----------
    def _current_agent_info(self, conn, task_row: int) -> tuple[Optional[int], Optional[str]]:
        row = conn.execute(
            """SELECT tr.agent_id, a.agent_name
               FROM task_routing tr
               JOIN agents a ON a.id = tr.agent_id
               WHERE tr.task_id = ?
               ORDER BY tr.id DESC LIMIT 1""",
            (task_row,),
        ).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def _current_agent_id(self, conn, task_row: int) -> Optional[int]:
        return self._current_agent_info(conn, task_row)[0]

    def _check_loop_guard(self, conn, task_row: int, failure_type: str, error: str = "",
                          target_agent: Optional[str] = None,
                          is_reassign: bool = False) -> GuardDecision:
        return check_recovery_allowed(
            conn,
            task_row,
            failure_type,
            error=error,
            max_total_attempts=self.max_total_attempts,
            max_same_failure=self.max_same_failure,
            target_agent=target_agent,
            is_reassign=is_reassign,
        )

    def _plan_retry(self, conn, task_row: int, failure_type: str,
                    error: str = "") -> Optional[dict]:
        """Geçici hata ve hak varsa görevi aynı ajana yeniden göndermeyi planlar."""
        if not self._check_loop_guard(conn, task_row, failure_type, error=error).allowed:
            return None
        agent_id, agent_name = self._current_agent_info(conn, task_row)
        # Ekip modunda satırın agent_id'si makine değiştikçe güncellenir; makine başına
        # sıfırlanıp N × MAX_TASK_RETRIES patlaması olmaması için görev genelinde sayılır.
        scope_agent_id = None if (self.network == "team" or is_pool_agent(agent_name)) else agent_id
        used = retries_used(conn, task_row, agent_id=scope_agent_id)
        if not is_transient(failure_type) or used >= self.max_retries:
            return None
        delay = backoff_delay(used + 1, self.retry_backoff)
        planned = schedule_retry(conn, task_row, failure_type, delay)
        if planned is None:
            return None
        return {**planned, "kind": "retry", "no": used + 1, "max": self.max_retries, "delay": delay}

    def _find_reassign_candidate(self, conn, task_row: int, failure_type: str,
                                 current_agent: str, error: str = "") -> Optional[dict]:
        """S4-06: Görev başka bir ajana aktarılabilir mi? Adayı ve hariç tutulanları döner."""
        if not self._check_loop_guard(conn, task_row, failure_type, error=error).allowed:
            return None
        if self.max_reassignments <= 0 or not can_reassign(failure_type):
            return None
        if reassignments_used(conn, task_row) >= self.max_reassignments:
            return None
        tried = set(tried_agents(conn, task_row))
        if current_agent:
            tried.add(current_agent)

        if self.network == "team" or is_pool_agent(current_agent):
            if not self.pool.has_alternative(tried):
                return None
            return {
                "target_agent": POOL_AGENT,
                "excluded": sorted(tried),
                "reason": "ekipte başka bilgisayar seçilecek",
            }

        row = conn.execute(
            "SELECT category, requirements_json FROM tasks WHERE id = ?", (task_row,)
        ).fetchone()
        if row is None:
            return None
        category, req_json = row
        weights = None
        if req_json:
            try:
                import json
                weights = json.loads(req_json)
            except (TypeError, ValueError):
                weights = None

        agents = load_worker_agents(conn)
        if category != code_review.REVIEW_CATEGORY:
            agents = [a for a in agents if a.get("category") != code_review.REVIEW_CATEGORY]
        for a in agents:
            if a["agent_id"] in self.status:
                a["status"] = self.status[a["agent_id"]]

        selection = select_fallback(
            category=category,
            agents=agents,
            weights=weights,
            exclude=tried,
            prefer_same_category=True,
            allow_cross=self.allow_cross_category,
            min_score=self.min_fallback_score,
        )
        if selection.agent_id is None:
            return None
        if not self._check_loop_guard(
            conn, task_row, failure_type, error=error,
            target_agent=selection.agent_id, is_reassign=True,
        ).allowed:
            return None
        return {
            "target_agent": selection.agent_id,
            "score": selection.score,
            "reason": selection.reason,
            "excluded": sorted(tried),
        }

    def _can_recover(self, conn, task_row: int, failure_type: str,
                     current_agent: str, error: str = "") -> bool:
        """Görev aynı ajanda yeniden denenecek veya başka ajana aktarılacak mı?"""
        if not self._check_loop_guard(conn, task_row, failure_type, error=error).allowed:
            return False
        agent_id, agent_name = self._current_agent_info(conn, task_row)
        scope_agent_id = None if (self.network == "team" or is_pool_agent(agent_name or current_agent)) else agent_id
        if is_transient(failure_type) and retries_used(conn, task_row, agent_id=scope_agent_id) < self.max_retries:
            return True
        return self._find_reassign_candidate(conn, task_row, failure_type, current_agent, error=error) is not None

    def _plan_reassign(self, conn, task_row: int, failure_type: str,
                       from_agent: str, error: str = "") -> Optional[dict]:
        """Başarısız görevi daha önce denenmemiş en uygun ikinci ajana aktarır."""
        cand = self._find_reassign_candidate(conn, task_row, failure_type, from_agent, error=error)
        if cand is None:
            return None
        if cand["target_agent"] == POOL_AGENT:
            self._ensure_pool_agent(conn)
        context_patch = {
            "reassigned_from": from_agent,
            "previous_error": str(error or "")[:300],
            "excluded_agents": cand["excluded"],
        }
        planned = schedule_reassign(
            conn, task_row, cand["target_agent"], failure_type, context_patch=context_patch
        )
        if planned is None:
            return None
        return {
            **planned,
            "kind": "reassign",
            "from_agent": from_agent,
            "to_agent": cand["target_agent"],
            "reason": cand["reason"],
            "no": reassignments_used(conn, task_row),
            "max": self.max_reassignments,
        }

    def _plan_recovery_guarded(self, conn, task_row: int, failure_type: str,
                               from_agent: str, error: str = "",
                               allow_retry: bool = True) -> tuple[Optional[dict], GuardDecision]:
        """Önce Loop Guard denetimi; uygunsa S4-05 (retry) veya S4-06 (reassign)."""
        guard = self._check_loop_guard(conn, task_row, failure_type, error=error)
        if not guard.allowed:
            return None, guard
        if allow_retry:
            retry = self._plan_retry(conn, task_row, failure_type, error=error)
            if retry is not None:
                return retry, guard
        reassigned = self._plan_reassign(conn, task_row, failure_type, from_agent, error=error)
        return reassigned, guard

    def _plan_recovery(self, conn, task_row: int, failure_type: str,
                       from_agent: str, error: str = "", allow_retry: bool = True) -> Optional[dict]:
        """Önce aynı ajanda yeniden deneme (S4-05); olmazsa başka ajana aktarma (S4-06)."""
        return self._plan_recovery_guarded(
            conn, task_row, failure_type, from_agent, error=error, allow_retry=allow_retry,
        )[0]

    def _report_failure(self, category, failure_type, hint, recovery, blocked, agent, task_id,
                        guard: Optional[GuardDecision] = None) -> None:
        if recovery and recovery.get("kind") == "reassign":
            to_agent = recovery["to_agent"]
            if to_agent == POOL_AGENT:
                msg = (f"{category} görevi {agent} bilgisayarından başka ekip bilgisayarına "
                       f"aktarılıyor [{failure_type}] ({recovery['no']}/{recovery['max']}) — {hint}")
            else:
                msg = (f"{category} görevi {agent}'den {to_agent}'a aktarıldı [{failure_type}] "
                       f"({recovery['no']}/{recovery['max']}) — {hint}")
            self.events.add(
                "reassign", msg,
                agent=to_agent, from_agent=agent, to_agent=to_agent,
                task_id=task_id, failure_type=failure_type, hint=hint,
            )
            return
        if recovery:
            self.events.add("retry", f"{category} [{failure_type}]: {agent} ajanına "
                                     f"{int(recovery['delay'])} sn sonra yeniden gönderilecek "
                                     f"({recovery['no']}/{recovery['max']}) — {hint}",
                            agent=agent, task_id=task_id, failure_type=failure_type, hint=hint)
            return
        if task_id:
            self.pool.cancel(task_id)
        if guard is not None and not guard.allowed:
            detail = {**guard.details, "failure_type": failure_type, "guard_code": guard.code}
            self.events.add(
                "loop_guard",
                f"{category} durduruldu: {guard.reason}",
                agent=agent, task_id=task_id, **detail,
            )
        why = " (yeniden deneme hakkı bitti)" if is_transient(failure_type) else ""
        tail = f"; {len(blocked)} bağımlı görev çalıştırılmayacak" if blocked else ""
        self.events.add("error", f"{category} başarısız [{failure_type}]{why}: {hint}{tail}",
                        agent=agent, task_id=task_id, failure_type=failure_type, hint=hint)

    def process_retries(self) -> list[dict]:
        """Zamanı gelen yeniden deneme ve aktarmaları ajanlarına gönderir."""
        done = []
        # Ajan görevi çok hızlı bitirirse (ör. Ollama hâlâ kapalı) sonucu, gönderim DB'ye
        # "sent" yazılmadan gelebilir; dağıtım sürüyor sayılınca sonuç bekletilip sonra işlenir.
        self._begin_distributing()
        try:
            for _ in range(max(1, self.max_reassignments) + 2):
                with self._connect() as conn:
                    due = due_retries(conn)
                if not due:
                    break
                batch = self._send_retries(due)
                done.extend(batch)
                if not any((not d["ok"]) and d.get("reassigned") for d in batch):
                    break
        finally:
            self._finish_distributing()
        return done

    def _send_retries(self, due: list) -> list[dict]:
        done = []
        for item in due:
            try:
                # Ekip modunda görev, onu yapan bilgisayara değil yine havuza gider: o an
                # boşta olan en uygun bilgisayar alır (kapanan bilgisayarı beklemez)
                target = POOL_AGENT if is_pool_agent(item["agent_name"]) else item["agent_name"]
                client = self._client_for(item["requirement_id"])
                send_fn = getattr(client, "send", client)
                ok = bool(send_fn(target, item["payload"]))
                error = "" if ok else "Gönderim başarısız oldu"
            except Exception as exc:
                ok, error = False, f"{item['agent_name']} ajanına ulaşılamadı: {exc}"
            with self._connect() as conn:
                if ok:
                    self._pool_delivered.pop(str(item["task_id"] or ""), None)
                    mark_retry_sent(conn, item["routing_id"])
                    conn.commit()
                    self._sync_pool_routing()
                    if item.get("attempt_kind") == "reassign":
                        self.events.add(
                            "reassign",
                            f"{item['category']} görevi {item['agent_name']} ajanına aktarılarak gönderildi",
                            agent=item["agent_name"], task_id=item["task_id"],
                        )
                    else:
                        self.events.add("retry", f"{item['category']} görevi {item['agent_name']} "
                                                 "ajanına yeniden gönderildi",
                                        agent=item["agent_name"], task_id=item["task_id"])
                    self.status.pop(item["agent_name"], None)
                    done.append({**item, "ok": True})
                    continue
                conn.execute("UPDATE task_routing SET error_message = ? WHERE id = ?",
                             (error, item["routing_id"]))
                hint = self._record_failure_type(conn, item["task_row"], AGENT_OFFLINE,
                                                 item["agent_name"])
                allow_retry = item.get("attempt_kind") != "reassign"
                recovery, guard = self._plan_recovery_guarded(
                    conn, item["task_row"], AGENT_OFFLINE, item["agent_name"],
                    error=error, allow_retry=allow_retry,
                )
                blocked = []
                if not recovery:
                    conn.execute("UPDATE task_routing SET dispatch_status = 'failed' WHERE id = ?",
                                 (item["routing_id"],))
                    conn.execute("UPDATE tasks SET status = 'failed' WHERE id = ?", (item["task_row"],))
                    blocked = _fail_dependents(conn, item["task_row"])
                conn.commit()
            self._report_failure(item["category"], AGENT_OFFLINE, hint, recovery, blocked,
                                 item["agent_name"], item["task_id"], guard=guard)
            if not recovery:
                self._finalize_conflicts_for_task(item["task_id"])
            done.append({
                **item,
                "ok": False,
                "error": error,
                "reassigned": bool(recovery and recovery.get("kind") == "reassign"),
            })
        return done

    def start_polling(self) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self.poll_once()
                    self.check_timeouts()
                    self.process_retries()
                except Exception as exc:  # izleme döngüsü hiçbir hatada durmasın
                    logger.warning("Heartbeat yoklaması başarısız: %s", exc)
                self._stop.wait(self.poll_interval)
        self._poller = threading.Thread(target=loop, daemon=True)
        self._poller.start()

    # ---------- görev sonuçları (S3-05) ----------
    def handle_result(self, message: dict) -> dict:
        """POST /api/results ile gelen TASK_RESULT'ı işler ve mesaj akışına ekler.
        Hatalı mesajda protocol.ProtocolError / result_receiver.ResultError fırlatır.

        Ajan görevi çok hızlı bitirirse (ör. Ollama kapalı) sonucu, Master görevleri
        DB'ye yazmadan gelebilir. Dağıtım sürerken bilinmeyen (ya da gönderimi henüz
        kaydedilmemiş bekleyen) görevin sonucu bekletilir ve kayıt bitince işlenir."""
        try:
            return self._record_result(message)
        except ResultError as exc:
            if exc.status != 404 and not exc.not_yet_sent:
                raise
            with self._early_lock:
                if self._distributing:
                    self._early_results.append(message)
                    return {"recorded": False, "queued": True, "task_id": message.get("task_id"),
                            "reason": "Dağıtım sürüyor; sonuç görev kaydedilince işlenecek"}
            return self._record_result(message)  # bu arada kaydedilmiş olabilir

    def _record_result(self, message: dict) -> dict:
        with self._result_lock:
            info = self._record_result_locked(message)
        # Aktarılan görev (sonuç hatası veya bağımlı görev gönderim hatası) hemen gönderilir.
        has_reassigned_dep = any(d.get("reassigned") for d in (info.get("dispatched") or []))
        if info.get("reassign") or has_reassigned_dep:
            self.process_retries()
        # Ajanları yoklamak ağ isteğidir (uzak ajan kapalıysa her biri saniyeler sürer);
        # kilidin dışında yapılır ki aynı anda gelen diğer sonuç beklemesin.
        if info.get("dispatched") or info.get("reassign"):
            self.poll_once()
        return info

    def _record_result_locked(self, message: dict) -> dict:
        self._sync_pool_routing()  # ekipten gelen sonuç, ataması DB'ye yazılmadan gelmiş olabilir
        if self._is_review_result(message):  # S4-04: review ajanının inceleme sonucu
            return self._record_review_result(message)
        wire, sender = str(message.get("task_id") or ""), str(message.get("agent_name") or "")
        delivered = self._pool_delivered.get(wire)
        if sender.startswith(MEMBER_PREFIX) and delivered and delivered != sender:
            # Görev, bağlantısı koptu sanılan bilgisayardan başkasına da verilmişti ve onlardan
            # birinin sonucu zaten kabul edildi (görev incelemede bekliyor olabilir): ikinci
            # sonuç yok sayılır, bilgisayar boşa çıkar.
            self.pool.release(sender, wire)
            self.events.add("system", f"TASK_RESULT ← {sender}: görev {delivered} tarafından "
                                      "bitirilmişti, bu sonuç yok sayıldı", agent=sender, task_id=wire)
            return {"task_id": wire, "agent_name": sender, "recorded": False,
                    "reason": f"Görevin sonucu {delivered} tarafından zaten gönderildi"}
        with self._connect() as conn:
            info = receive_result(conn, message)
        agent, category = info["agent_name"], info["category"]
        sender = info.get("sender") or agent
        if info["recorded"] and str(sender).startswith(MEMBER_PREFIX):
            self._pool_delivered[wire] = sender
            while len(self._pool_delivered) > 500:
                self._pool_delivered.pop(next(iter(self._pool_delivered)))
        if info.get("took_over_from"):
            self.events.add("system", f"{agent}: geç gelen sonuç kabul edildi (görev bağlantısı koptu "
                                      f"sanılıp {info['took_over_from']} üzerine alınmıştı)",
                            agent=agent, task_id=info["task_id"])
        if not info["recorded"] and str(sender).startswith(MEMBER_PREFIX):
            self.pool.release(sender, info["task_id"])  # görevi başkası bitirdi: bilgisayar boşa çıksın
        if not info["recorded"]:
            self.events.add("system", f"TASK_RESULT ← {agent}: {category} için {info['reason']}",
                            agent=agent, task_id=info["task_id"])
        elif info["status"] == "done":
            text = info["summary"] or (", ".join(info["files"]) or "çıktı yok")
            self.events.add("result", f"TASK_RESULT ← {agent}: {category} tamamlandı ({text})",
                            agent=agent, task_id=info["task_id"], status="done",
                            files=info["files"], duration_ms=info["duration_ms"])
        else:
            failure_type = message.get("failure_type") or classify_failure(info["error"], category)
            info["failure_type"] = failure_type
            self.events.add("result", f"TASK_RESULT ← {agent}: {category} başarısız "
                                      f"[{failure_type}]: {info['error']}",
                            agent=agent, task_id=info["task_id"], status="failed",
                            duration_ms=info["duration_ms"], failure_type=failure_type,
                            hint=self._hint(failure_type, agent))
        # Görev bitti: ajanın gerçek durumu (kuyruk boşsa online) bir sonraki yoklamada
        # DB'ye yeniden yazılsın. DB'deki "busy" başka bir süreçten (main.py) gelmiş olabilir.
        self.status.pop(agent, None)
        if info["recorded"] and str(agent).startswith(MEMBER_PREFIX):
            self.pool.complete(agent, info["task_id"], info["status"] == "done")
        if info["recorded"]:  # S4-04: kod incelemesi
            if info["status"] == "done" and code_review.is_enabled(config, category):
                reviewer = self._reviewer()
                if reviewer is not None:
                    return self._start_review(message, info, reviewer)
                self._review_skipped(info)  # review ajanı yok: eski akış (incelemesiz) devam eder
            if info["status"] == "failed" and self._rework_failed(message, info):
                return info
        if info["recorded"]:
            ft = info.get("failure_type")
            row, will_recover = None, False
            if ft:  # S4-05/S4-06: yeniden deneme veya aktarma olacaksa bağımlılar failed olmasın
                with self._connect() as conn:
                    row = conn.execute("SELECT id FROM tasks WHERE task_id = ?",
                                       (info["task_id"],)).fetchone()
                    will_recover = bool(row) and self._can_recover(
                        conn, row[0], ft, agent, error=info["error"]
                    )
            info["dispatched"] = self._continue_chain(message, info, fail_dependents=not will_recover)
            if ft and row:  # sonuç kaydedildikten sonra türü yaz, gerekirse yeniden dene / aktar
                with self._connect() as conn:
                    # S4-07 may have replaced the failed integration task's wire ID.
                    still_current = conn.execute("SELECT 1 FROM tasks WHERE task_id=?", (info["task_id"],)).fetchone()
                if not still_current:
                    self.events.add("run", "S4-07: conflict revision scheduled", task_id=info["task_id"])
                    self._write_project(info["requirement_id"])
                    return info
                with self._connect() as conn:
                    hint = self._record_failure_type(conn, row[0], ft, agent)
                    if will_recover:
                        recovery, guard = self._plan_recovery_guarded(
                            conn, row[0], ft, agent, error=info["error"]
                        )
                    else:
                        recovery = None
                        guard = self._check_loop_guard(conn, row[0], ft, error=info["error"])
                    conn.commit()
                info["retry"] = recovery if (recovery and recovery["kind"] == "retry") else None
                info["reassign"] = recovery if (recovery and recovery["kind"] == "reassign") else None
                info["guard"] = (
                    {"allowed": guard.allowed, "code": guard.code, "reason": guard.reason, **guard.details}
                    if guard is not None and not guard.allowed else None
                )
                # yeniden denenecekse / aktarılacaksa ya da hak bittiyse / kalıcı hataysa: tür + ipucu panele
                self._report_failure(category, ft, hint, recovery, info.get("blocked", []),
                                     agent, info["task_id"], guard=guard)
            self._write_project(info["requirement_id"])
        return info

    # ---------- S4-04: kod incelemesi ----------
    def _reviewer(self) -> Optional[str]:
        """Bu moddaki review ajanı; yoksa ya da kapalıysa None (inceleme atlanır).
        Ekip modunda inceleme de ekip havuzuna gider (boştaki en uygun bilgisayar yapar)."""
        if self.network == "team":
            return POOL_AGENT if self.pool.has_active() else None
        rows = self._agent_rows()
        for name in self.endpoints:
            if rows.get(name, (None, None))[0] == code_review.REVIEW_CATEGORY and \
                    self.status.get(name) != "offline":
                return name
        return None

    def _is_review_result(self, message: dict) -> bool:
        task_id = message.get("task_id") if isinstance(message, dict) else None
        if not task_id:
            return False
        with self._connect() as conn:
            return code_review.get_review(conn, task_id) is not None

    def _review_skipped(self, info: dict) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE task_id = ?",
                               (info["task_id"],)).fetchone()
            if row is None or not code_review.table_exists(conn):
                return
            previous = code_review.rework_in_progress(conn, row[0])
            if previous:
                code_review.set_rework(conn, previous["review_id"], "done")
            code_review.create_review(conn, row[0], None, status="skipped",
                                      summary="Review ajanı çalışmıyor; inceleme atlandı")
            conn.commit()
        self.events.add("review", f"{info['category']}: review ajanı çalışmıyor, kod incelemesi "
                                  "atlandı", task_id=info["task_id"])

    def _start_review(self, message: dict, info: dict, reviewer: str) -> dict:
        """Kod görevinin başarılı sonucu: kaydedilir, görev 'in_progress' kalır (bağımlılar
        bekler) ve çıktı review ajanına gönderilir. Review ajanı yoksa incelemesiz devam edilir."""
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE task_id = ?",
                               (info["task_id"],)).fetchone()[0]
            previous = code_review.rework_in_progress(conn, row)
            save_task_result(conn, message, hold=True)
            if previous:  # düzeltilmiş sürüm geldi; bir sonraki turda yeniden incelenir
                code_review.set_rework(conn, previous["review_id"], "done")
                conn.commit()
        self._write_project(info["requirement_id"])
        info["review"] = self._send_review(row, info, reviewer)
        info["dispatched"] = [] if info["review"] else \
            self._accept_after_review(row, info["requirement_id"])
        return info

    def _send_review(self, row: int, info: dict, reviewer: str) -> Optional[dict]:
        category = info["category"]
        with self._connect() as conn:
            review_id, round_no = code_review.create_review(conn, row, reviewer)
            payload = code_review.review_payload(conn, row, review_id, round_no)
            conn.commit()
        try:
            ok = bool(self._client_for(info["requirement_id"]).send(reviewer, payload))
            error = "" if ok else "Gönderim başarısız oldu"
        except Exception as exc:  # noqa: BLE001  ajan kapalı: inceleme atlanır, yapım durmaz
            ok, error = False, str(exc)
        if not ok:
            with self._connect() as conn:
                code_review.finish_review(conn, review_id, "error",
                                          summary=f"İnceleme gönderilemedi: {error}")
                conn.commit()
            self.events.add("error", f"{category} kod incelemesine gönderilemedi ({error}); "
                                     "inceleme atlandı", agent=reviewer, task_id=info["task_id"])
            return None
        self.status.pop(reviewer, None)
        self.events.add("review", f"Kod incelemesi → {reviewer}: {category} çıktısı inceleniyor "
                                  f"(tur {round_no})", agent=reviewer, task_id=info["task_id"],
                        review_id=review_id)
        return {"review_id": review_id, "round": round_no, "agent": reviewer}

    def _record_review_result(self, message: dict) -> dict:
        """Review ajanının TASK_RESULT'ı: onay -> görev 'done' ve sıradakiler gönderilir;
        ciddi sorun -> görev yorumlarla kodu yazan ajana geri gönderilir (hak varsa)."""
        msg = protocol.validate_message(message, expected_type=protocol.TASK_RESULT)
        review_id, agent = msg["task_id"], msg["agent_name"]
        with self._connect() as conn:
            review = code_review.get_review(conn, review_id)
        category, row, req = review["category"], review["task_row"], review["requirement_id"]
        info = {"task_id": review["task_id"], "review_id": review_id, "category": "review",
                "reviewed_category": category, "agent_name": agent, "requirement_id": req,
                "status": msg["status"], "recorded": False, "dispatched": []}
        if review["status"] != code_review.OPEN:
            self.events.add("system", f"İnceleme sonucu ← {agent}: {category} incelemesi zaten "
                                      f"'{review['status']}'; geç gelen sonuç yok sayıldı", agent=agent)
            return info
        if review["agent_name"] not in (agent, POOL_AGENT):
            raise ResultError(f"İnceleme {agent} ajanına atanmadı (atanan: {review['agent_name']})", 409)
        self._unsynced.pop(review_id, None)
        if str(agent).startswith(MEMBER_PREFIX):
            self.pool.complete(agent, review_id, msg["status"] == "done")
        self.status.pop(agent, None)
        info["recorded"] = True
        details = msg.get("details") or {}
        report = next(iter((msg.get("files") or {}).values()), None)
        summary, model = msg.get("summary") or "", msg.get("model_name")

        def finish(status, text=None):
            with self._connect() as conn:
                code_review.finish_review(conn, review_id, status, details, report,
                                          text or summary, model, agent)
                conn.commit()

        if msg["status"] == "failed":
            finish("error", f"İnceleme yapılamadı: {msg.get('error')}")
            self.events.add("error", f"Kod incelemesi ← {agent}: {category} incelenemedi "
                                     f"({msg.get('error')}); görev incelenmeden kabul edildi",
                            agent=agent, task_id=review["task_id"])
            info["dispatched"] = self._accept_after_review(row, req)
            return info

        serious = int(details.get("serious") or 0)
        if details.get("verdict") != "changes_requested":
            finish("approved", summary or "Onaylandı")
            self.events.add("review", f"Kod incelemesi ← {agent}: {category} onaylandı "
                                      f"({summary or 'ciddi sorun yok'})",
                            agent=agent, task_id=review["task_id"], status="approved")
            info["dispatched"] = self._accept_after_review(row, req)
            return info

        with self._connect() as conn:
            used = code_review.rounds_sent_back(conn, row)
        if used >= self.review_rounds:
            finish("accepted_with_issues")
            self.events.add("error", f"{category}: {self.review_rounds} düzeltme turundan sonra "
                                     f"hâlâ {serious} ciddi sorun var; yapım devam ediyor, sorunlar "
                                     f"review/{category}.md raporunda",
                            agent=agent, task_id=review["task_id"], status="accepted_with_issues")
            info["dispatched"] = self._accept_after_review(row, req)
            return info

        feedback = details.get("feedback") or \
            code_review.fallback_feedback(details.get("findings") or [], review["round"])
        finish("changes_requested")
        author, error = self._send_back(row, review, feedback)
        if error is None:
            self.events.add("review", f"Kod incelemesi ← {agent}: {category} için {serious} ciddi "
                                      f"sorun ({summary}); görev yorumlarla {author} ajanına "
                                      f"düzeltmesi için geri gönderildi ({used + 1}/{self.review_rounds})",
                            agent=agent, task_id=review["task_id"], status="changes_requested")
            self._write_project(req)
            return info
        with self._connect() as conn:
            code_review.set_rework(conn, review_id, "failed", error)
            conn.execute("UPDATE code_reviews SET status = 'accepted_with_issues' WHERE review_id = ?",
                         (review_id,))
            conn.commit()
        self.events.add("error", f"{category} düzeltmesi için {author} ajanına geri gönderilemedi "
                                 f"({error}); görev sorunlarıyla kabul edildi",
                        agent=author, task_id=review["task_id"])
        info["dispatched"] = self._accept_after_review(row, req)
        return info

    def _send_back(self, row: int, review: dict, feedback: str) -> tuple:
        """Görevi inceleme yorumlarıyla kodu yazan ajana geri gönderir.
        Döndürür: (ajan adı, hata ya da None)."""
        with self._connect() as conn:
            routing_id, author, payload = code_review.rework_payload(conn, row, feedback,
                                                                     review["round"])
            code_review.mark_rework_sent(conn, routing_id, payload)
            code_review.set_rework(conn, review["review_id"], "sent")
            conn.commit()
        # Ekip modunda görev yine havuza gider: o an boştaki en uygun bilgisayar düzeltir
        target = POOL_AGENT if is_pool_agent(author) else author
        try:
            ok = bool(self._client_for(review["requirement_id"]).send(target, payload))
            error = None if ok else "Gönderim başarısız oldu"
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
        if error is None:
            self._sync_pool_routing()
            self.status.pop(author, None)
        return author, error

    def _rework_failed(self, message: dict, info: dict) -> bool:
        """Geri gönderilen görevin düzeltmesi başarısız olduysa incelenmiş önceki sürüm
        kullanılır: görev 'done' olur, bağımlılar o sürümle devam eder. Böyle bir durum
        değilse False (normal hata akışı, S4-05)."""
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE task_id = ?",
                               (info["task_id"],)).fetchone()
            review = code_review.rework_in_progress(conn, row[0]) if row else None
            if review is None:
                return False
            code_review.set_rework(conn, review["review_id"], "failed", info["error"])
            conn.execute("UPDATE code_reviews SET status = 'accepted_with_issues' WHERE review_id = ?",
                         (review["review_id"],))
            conn.execute("UPDATE task_routing SET error_message = NULL WHERE id = "
                         "(SELECT MAX(id) FROM task_routing WHERE task_id = ?)", (row[0],))
            conn.commit()
        self.events.add("error", f"{info['category']} düzeltmesi başarısız ({info['error']}); "
                                 "incelenen önceki sürüm kullanılıyor, sorunlar "
                                 f"review/{info['category']}.md raporunda",
                        agent=info["agent_name"], task_id=info["task_id"])
        info["dispatched"] = self._accept_after_review(row[0], info["requirement_id"])
        return True

    def _accept_after_review(self, row: int, requirement_id) -> list:
        """İncelemesi biten görevi 'done' yapar ve sırası gelen görevleri gönderir."""
        with self._connect() as conn:
            code_review.accept_task(conn, row)
            conn.commit()
        dispatched = self._dispatch_ready_logged(requirement_id)
        self._write_project(requirement_id)
        return dispatched

    def _dispatch_ready_logged(self, requirement_id) -> list:
        self._begin_distributing()
        try:
            with self._connect() as conn:
                dispatched = dispatch_ready(conn, self._client_for(requirement_id), requirement_id,
                                            fail_on_dispatch_error=False)
            self._sync_pool_routing()
        finally:
            self._finish_distributing()
        self._log_dispatched(dispatched)
        return dispatched

    def check_review_timeouts(self) -> list:
        """REVIEW_TIMEOUT içinde sonucu gelmeyen incelemeler: görev incelenmeden kabul edilir."""
        dispatched = []
        with self._result_lock:
            with self._connect() as conn:
                expired = code_review.expired_reviews(conn, self.review_timeout)
                for review in expired:
                    code_review.finish_review(
                        conn, review["review_id"], "error",
                        summary=f"İnceleme zaman aşımı: {int(self.review_timeout)} sn içinde sonuç gelmedi")
                conn.commit()
            for review in expired:
                self._unsynced.pop(review["review_id"], None)
                self.events.add("error", f"{review['category']} kod incelemesi zaman aşımına uğradı "
                                         f"({review['agent_name']}); görev incelenmeden kabul edildi",
                                agent=review["agent_name"], task_id=review["task_id"])
                dispatched.extend(self._accept_after_review(review["task_row"], review["requirement_id"]))
        if any(d.get("reassigned") for d in dispatched):
            self.process_retries()
        return expired

    # ---------- S4-01: proje klasörü ----------
    def _write_project(self, requirement_id) -> Optional[dict]:
        if requirement_id is None:
            return None
        try:
            with self._connect() as conn:
                written = write_project(conn, requirement_id, self.projects_dir)
        except OSError as exc:
            self.events.add("error", f"Proje klasörü yazılamadı: {exc}")
            return None
        return written

    def _requirement_id(self, requirement_id=None) -> int:
        with self._connect() as conn:
            if requirement_id is None:
                row = conn.execute("SELECT MAX(id) FROM requirements").fetchone()
            else:
                row = conn.execute("SELECT id FROM requirements WHERE id = ?",
                                   (int(requirement_id),)).fetchone()
        if not row or row[0] is None:
            raise KeyError("Gereksinim bulunamadı")
        return int(row[0])

    # ---------- S4-03: testleri tekrar çalıştır ----------
    def rerun_tests(self, task_id: str) -> dict:
        """Testing adımının kayıtlı test dosyasını (task_results) backend'in güncel koduna
        karşı LLM çağırmadan yeniden çalıştırır ve adımın details/summary'sini günceller.

        Backend kodu: proje klasöründeki backend/app.py (elle düzenlenmiş olabilir), yoksa
        backend adımının veritabanındaki son başarılı sonucu. Dosyalar TASK_RESULT ile
        Master'a geldiği için ekip modunda da çalışır (test hangi bilgisayarda üretilmiş
        olursa olsun). Görev / dosya yoksa KeyError, testing adımı değilse ValueError."""
        with self._connect() as conn:
            task = conn.execute("SELECT id, requirement_id, category FROM tasks WHERE task_id = ?",
                                (str(task_id),)).fetchone()
            if task is None:
                raise KeyError("Görev bulunamadı")
            task_row, requirement_id, category = task
            if category != "testing":
                raise ValueError("Yalnızca testing adımının testleri yeniden çalıştırılabilir")
            result = conn.execute("SELECT id, output FROM task_results WHERE task_id = ? "
                                  "ORDER BY id DESC LIMIT 1", (task_row,)).fetchone()
            stored = collect_files(conn, requirement_id)
            old = (requirement_progress(conn, requirement_id) or {}).get("steps", [])
        test_code = _output_files(result[1] if result else None).get(TEST_FILE)
        if not test_code:
            raise KeyError(f"Kayıtlı test dosyası yok ({TEST_FILE}): testing adımı henüz "
                           "dosya üretmedi")
        disk_app = project_dir(self.projects_dir, requirement_id) / APP_FILE
        if disk_app.is_file():
            app_code, source = disk_app.read_text(encoding="utf-8"), str(disk_app)
        else:
            app_code, source = stored.get(APP_FILE), "veritabanı (backend adımının son sonucu)"
        if not app_code:
            raise KeyError(f"Backend kodu yok ({APP_FILE}): backend adımı başarılı bitmedi")
        role = load_role("testing")
        report = role.run_saved_tests(test_code, app_code)
        previous = next((s.get("details") or {} for s in old if s["task_id"] == str(task_id)), {})
        details = {**previous, **{k: report[k] for k in role.REPORT_KEYS},
                   "rerun_at": _now(), "backend_source": source}
        summary = report["error"] or role.unittest_report.summary_text(report)
        with self._connect() as conn:
            save_details(conn, result[0], details)
            conn.execute("UPDATE task_results SET summary = ? WHERE id = ?", (summary, result[0]))
            conn.commit()
        names = ", ".join(report["failing_tests"])
        self.events.add("result", f"Testler yeniden çalıştırıldı (LLM'siz): {summary}"
                                  + (f" — geçmeyen: {names}" if names else ""),
                        task_id=str(task_id), failure_kind=report["failure_kind"])
        return {"task_id": str(task_id), "requirement_id": requirement_id,
                "summary": summary, "details": details}

    def project_info(self, requirement_id) -> dict:
        target = project_dir(self.projects_dir, requirement_id)
        files = project_files(self.projects_dir, requirement_id)
        info = {"path": str(target) if files else None, "files": sorted(files)}
        if self.github is not None:
            from github_publisher import repo_record
            with self._connect() as conn:
                info["github"] = repo_record(conn, requirement_id)
        return info

    def project_archive(self, requirement_id=None) -> tuple:
        req_id = self._requirement_id(requirement_id)
        self._write_project(req_id)
        data = project_zip(self.projects_dir, req_id)
        if data is None:
            raise KeyError("Bu yapımda dosya üretilmedi")
        return req_id, data

    def publish_github(self, requirement_id=None) -> dict:
        """Gereksinimin proje klasörünü kullanıcının GitHub hesabına gönderir."""
        if self.github is None:
            raise RuntimeError("GitHub bağlantısı bu panelde etkin değil")
        req_id = self._requirement_id(requirement_id)
        self._write_project(req_id)
        files = project_files(self.projects_dir, req_id)
        with self._connect() as conn:
            progress = requirement_progress(conn, req_id)
            steps = "\n".join(f"- {s['label']}: {s['status']} ({s['agent'] or '-'}, {s['model'] or '-'})"
                              for s in progress["steps"])
            message = (f"CM6453 yapım #{req_id}: {progress['done']}/{progress['total']} adım tamamlandı"
                       f"\n\n{progress['requirement']['text'][:500]}\n\n{steps}")
            result = self.github.publish(conn, req_id, progress["requirement"]["text"], files, message)
        action = "yeni repo açıldı" if result["created"] else "repoya yeni commit gönderildi"
        self.events.add("system", f"GitHub: {result['full_name']} — {action} ({result['files']} dosya)")
        return result

    def _client_for(self, requirement_id) -> "_LoggingClient":
        client = self._clients.get(requirement_id)
        if client is None:  # ör. sistem yeniden başlatıldıktan sonra gelen sonuç
            context = {}
            with self._connect() as conn:  # parça parça yapımın planı kaybolmasın
                plan = load_plan(conn, requirement_id)
            if plan:
                context = {"build_mode": "parca", "plan": plan}
            client = _LoggingClient(self.events, self.endpoints, timeout=config.DISPATCH_TIMEOUT,
                                    context=context, pool_assign=self._pool_assign)
        return client

    def _continue_chain(self, message: dict, info: dict, fail_dependents: bool = True) -> list:
        """S3-07: sonucu task_results'a yazar; başarısızsa bekleyen bağımlı görevleri
        failed yapar, başarılıysa sırası gelen görevleri önceki çıktılarla gönderir."""
        self._begin_distributing()
        try:
            with self._connect() as conn:
                saved = save_and_dispatch_ready(conn, message,
                                                send=self._client_for(info["requirement_id"]),
                                                fail_dependents=fail_dependents,
                                                fail_on_dispatch_error=False)
            self._sync_pool_routing()
        finally:
            self._finish_distributing()
        info["blocked"] = saved["blocked"]
        if saved["blocked"] and not info.get("failure_type"):  # türlü hata _report_failure ile yazılır
            self.events.add("error", f"{info['category']} başarısız olduğu için "
                                     f"{len(saved['blocked'])} bağımlı görev çalıştırılmayacak",
                            task_id=info["task_id"])
        self._log_dispatched(saved["dispatched"])
        return saved["dispatched"]

    def _log_dispatched(self, dispatched: list) -> None:
        for item in dispatched:
            if item["send_status"] == "sent":
                self.events.add("run", f"Sıra {item['category']} görevinde: önceki çıktılarla "
                                       f"{item['agent_name']} ajanına gönderildi",
                                agent=item["agent_name"], task_id=item["task_id"])
                continue
            with self._connect() as conn:
                task_row = item.get("task_row_id")
                if task_row is None:
                    row = conn.execute("SELECT id FROM tasks WHERE task_id = ?",
                                       (item["task_id"],)).fetchone()
                    task_row = row[0] if row else None
                rec, blocked, hint = None, [], self._hint(AGENT_OFFLINE, item["agent_name"])
                guard = None
                if task_row is not None:
                    hint = self._record_failure_type(conn, task_row, AGENT_OFFLINE, item["agent_name"])
                    guard = self._check_loop_guard(
                        conn, task_row, AGENT_OFFLINE, error=item["error"] or ""
                    )
                    if guard.allowed:
                        rec = self._plan_reassign(
                            conn, task_row, AGENT_OFFLINE, item["agent_name"], error=item["error"] or ""
                        )
                        if rec is None:
                            rec = self._plan_retry(
                                conn, task_row, AGENT_OFFLINE, error=item["error"] or ""
                            )
                    if rec is None:
                        blocked = _fail_dependents(conn, task_row)
                conn.commit()
            self._report_failure(item["category"], AGENT_OFFLINE, hint, rec, blocked,
                                 item["agent_name"], item["task_id"], guard=guard)
            if rec is None:
                self._finalize_conflicts_for_task(item["task_id"])
            item["reassigned"] = bool(rec and rec.get("kind") == "reassign")

    def _begin_distributing(self) -> None:
        with self._early_lock:
            self._distributing += 1

    def _finish_distributing(self) -> None:
        with self._early_lock:
            self._distributing -= 1
            if self._distributing:
                return  # başka bir gönderim sürüyor; erken sonuçları o bitince işle
            early, self._early_results = self._early_results, []
        for message in early:
            try:
                self._record_result(message)
            except Exception as exc:  # bilinmeyen / hatalı sonuç diğerlerini engellemesin
                self.events.add("error", f"Erken gelen sonuç işlenemedi ({message.get('task_id')}): {exc}",
                                agent=message.get("agent_name"))

    def check_timeouts(self) -> list[dict]:
        self.check_review_timeouts()  # S4-04
        self.check_exhausted_reclaims()  # S4-06 Loop Guard
        with self._connect() as conn:
            # S4-04: incelemesi süren görevlerin ajanı işini bitirdi; onlar zaman aşımına düşmez
            # parça parça yapımda bir adım birkaç kısa LLM çağrısından oluşur: süre iki katı
            timeout = self.task_timeout * (2 if self.build_mode == "parca" else 1)
            expired = expire_overdue(conn, timeout,
                                     skip=code_review.open_review_task_rows(conn))
            for item in expired:  # S3-07: zaman aşımına uğrayanı bekleyenler de failed olur
                row = conn.execute("SELECT id FROM tasks WHERE task_id = ?",
                                   (item["task_id"],)).fetchone()
                if row:
                    rework = self._fail_rework_if_active(
                        conn, row[0], item["error"], item["agent_name"],
                        item["category"], item["task_id"],
                    )
                    if rework is not None:
                        item["rework_fallback"] = rework
                        item["recovery"] = {"kind": "rework_fallback"}
                        item["retry"] = None
                        item["reassign"] = None
                        item["blocked"] = []
                        continue
                    # S4-05 + S4-06: hata türü + ipucu; hak varsa aynı ajana, yoksa başka ajana
                    item["hint"] = self._record_failure_type(conn, row[0], TIMEOUT,
                                                             item["agent_name"])
                    rec, guard = self._plan_recovery_guarded(conn, row[0], TIMEOUT, item["agent_name"],
                                                             error=item["error"])
                    item["recovery"] = rec
                    item["guard"] = guard
                    item["retry"] = rec if (rec and rec["kind"] == "retry") else None
                    item["reassign"] = rec if (rec and rec["kind"] == "reassign") else None
                    item["blocked"] = [] if rec else _fail_dependents(conn, row[0])
            if expired:
                conn.commit()
        dispatched = []
        for item in expired:
            rw = item.get("rework_fallback")
            if rw is not None:
                self.events.add(
                    "error",
                    f"{rw['category']} düzeltmesi başarısız ({rw['error']}); "
                    f"incelenen önceki sürüm kullanılıyor, sorunlar review/{rw['category']}.md raporunda",
                    agent=rw["agent_name"], task_id=rw["task_id"],
                )
                dispatched.extend(self._accept_after_review(rw["task_row"], rw["requirement_id"]))
                continue
            self._report_failure(item["category"], TIMEOUT, item.get("hint", ""), item.get("recovery"),
                                 item.get("blocked", []), item["agent_name"], item["task_id"],
                                 guard=item.get("guard"))
        for item in expired:
            if not item.get("recovery"):
                self._finalize_conflicts_for_task(item["task_id"])
        if any(item.get("reassign") for item in expired) or any(d.get("reassigned") for d in dispatched):
            self.process_retries()
        return expired

    # ---------- LLM ----------
    def llm_status(self) -> dict:
        from llm_client import OllamaClient
        client = OllamaClient(model=config.MASTER_MODEL, base_url=_master_host(),
                              think=getattr(config, "OLLAMA_THINK", None))
        info = {"ollama": client.health_check(), "model": config.MASTER_MODEL}
        try:   # plan analizi RAIF DGX'te mi (shared/raif_local.json)
            import raif_client
            info["plan"] = raif_client.label()
        except Exception:  # noqa: BLE001
            info["plan"] = ""
        return info

    def master_models(self) -> dict:
        """Panelin Master kartındaki seçim kutusu: bu bilgisayarda yüklü modeller ve şu anki Master."""
        self._models_cache = None
        return {"current": config.MASTER_MODEL, "installed": self._installed_models() or []}

    def set_master_model(self, model: str) -> dict:
        """Master'ın yerel modelini çalışırken değiştirir (sonraki plan ondan yapılır). Panelin Master
        kartı da o modeli ve ölçülmüş puanlarını gösterir. Örn. 16 GB'lık Mac'te ekip üyesi
        qwen2.5-coder:7b ile çalışırken Master da aynı modeli kullansın (tek model bellekte)."""
        model = str(model or "").strip()
        installed = self._installed_models() or []
        if not model:
            raise ValueError("Model seçilmedi")
        if installed and model not in installed and f"{model}:latest" not in installed:
            raise ValueError(f"{model} bu bilgisayarda yüklü değil (indirmek için: ollama pull {model})")
        config.MASTER_MODEL = model
        skills = self.pool.skills_for(model) if self.pool.is_measured(model) else {}
        with self._connect() as conn:
            conn.execute("UPDATE agents SET model_name = ?, coding_score = ?, reasoning_score = ?, "
                         "context_score = ? WHERE agent_name = 'agent_mahmut'",
                         (model, skills.get("coding"), skills.get("reasoning"), skills.get("context")))
        self.events.add("system", f"Master modeli değişti: {model}", agent="Master")
        return self.master_models()

    def _make_llm(self, mode: str):
        if self._llm_factory:
            return self._llm_factory(mode)
        if mode == "ollama":
            from llm_client import OllamaClient
            uzak = _master_host() != config.OLLAMA_HOST
            # Uzak Master (ör. DGX) kendi model listesini taşır; yerel listeye göre düşürülmez
            model = config.MASTER_MODEL if uzak else self._usable_model(config.MASTER_MODEL, "Master")
            return OllamaClient(model=model, base_url=_master_host(),
                                timeout=config.OLLAMA_TIMEOUT,
                                think=getattr(config, "OLLAMA_THINK", None))
        from main import MockLLM
        return MockLLM()

    # Görev bölme yalnızca beş ajanın görev başlıklarını yazar; parça yapımında işin ayrıntısını plan
    # belirler. Uzun bir gereksinim belgesini (SLMS, ~9 KB) yerel 7B modele böldürmek 120 sn'yi aştı
    # ("Ollama zaman aşımına uğradı", 11 Ara): uzun belgede ya da model başarısız olursa standart görevler.
    LONG_REQUIREMENT = 1500

    def _break_down(self, llm, text: str, short: str, build_mode: str) -> list:
        from main import MockLLM
        if build_mode == "parca" and len(short) > self.LONG_REQUIREMENT and not isinstance(llm, MockLLM):
            self.events.add("run", "Uzun gereksinim belgesi: görevler standart beş ajana bölündü, "
                                   "ayrıntıyı plan belirleyecek")
            return break_down(MockLLM(), text)
        try:
            return break_down(llm, text)
        except Exception as exc:  # noqa: BLE001  zaman aşımı / geçersiz cevap
            if isinstance(llm, MockLLM):
                raise
            self.events.add("error", f"Görev bölme modelle yapılamadı ({exc}); standart görevler kullanılıyor")
            return break_down(MockLLM(), text)

    # ---------- görev dağıtımı ----------
    def run(self, requirement: str, mode: str = "mock", build_mode: Optional[str] = None) -> dict:
        """Gereksinimi böler, ajanlara dağıtır, sonucu döndürür.
        build_mode: "tek" (her ajan dosyasını tek seferde yazar) ya da "parca" (Sprint 5:
        Master önce plan.md hazırlar, ajanlar dosyalarını parça parça büyütür)."""
        build_mode = build_mode or getattr(config, "BUILD_MODE", "tek")
        if build_mode not in BUILD_MODES:
            raise ValueError(f"Bilinmeyen yapım biçimi: {build_mode} (tek / parca)")
        # Satır yapısı korunur: gereksinim belgesindeki başlıklar ve tablolar (sayfalar, kabul testleri)
        # satırlardan okunur; tek satıra indirilince SLMS belgesinde hiçbiri bulunamıyordu (11 Ara)
        text = "\n".join(line.rstrip() for line in str(requirement or "").replace("\r\n", "\n").split("\n")).strip()
        short = " ".join(text.split())
        if len(short) < getattr(config, "MIN_REQUIREMENT_LENGTH", 10):
            raise ValueError("Gereksinim en az 10 karakter olmalı.")
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Şu anda başka bir gereksinim işleniyor, biraz bekleyin.")
        started = time.monotonic()
        try:
            llm_label = "Ollama" if mode == "ollama" else "sahte LLM"
            self.events.add("run", f"Yeni gereksinim alındı ({llm_label}): {short[:80]}")
            team = self.network == "team"
            if team and not self.pool.has_active():
                raise RuntimeError("Ekipte aktif bilgisayar yok. Ekip arkadaşları kendi panellerindeki "
                                   "'Ekibe katıl' kartından modellerini seçip Aktif et'e basmalı.")
            llm = self._make_llm(mode)
            tasks = self._break_down(llm, text, short, build_mode)
            self.events.add("run", f"Gereksinim {len(tasks)} alt göreve bölündü")
            # S3-05: ajan görevi çalıştırırken gereksinimi ve LLM modunu bilsin
            shared_context = {"requirement": text, "llm": mode}
            plan = None
            if build_mode == "parca":
                # Sprint 5: plan parça parça detaylandırılır; her adım mesaj akışında görünür
                plan = make_plan(llm, text, on_step=lambda msg: self.events.add("run", msg))
                if plan.get("fallback"):
                    self.events.add("run", "Plan parçalara bölünemedi: bu yapım tek seferde yapılıyor")
                    plan, build_mode = None, "tek"
                else:
                    shared_context.update(build_mode="parca", plan=plan)
                    from task_dependencies import parallel_with_plan
                    parallel_with_plan(tasks)   # frontend backend'i beklemez, aynı anda çalışır
            self.build_mode = build_mode
            client = _LoggingClient(self.events, self.endpoints, timeout=config.DISPATCH_TIMEOUT,
                                    context=shared_context, pool_assign=self._pool_assign)
            self._begin_distributing()
            try:
                with self._connect() as conn:
                    if team:
                        self._ensure_pool_agent(conn)
                        candidates = [{"agent_id": POOL_AGENT, "category": None, "status": "online",
                                       "skills": self.pool.best_skills()}]
                        result = distribute(conn, text, tasks, send=client, endpoints=None,
                                            refresh=False, config=config, agents=candidates)
                    else:
                        result = distribute(conn, text, tasks, send=client, endpoints=self.endpoints,
                                            config=config)
                self._clients[result["requirement_id"]] = client
                if plan is not None:
                    with self._connect() as conn:
                        save_plan(conn, result["requirement_id"], plan)
                        conn.commit()
                    self._write_project(result["requirement_id"])
                self._sync_pool_routing()
            finally:
                self._finish_distributing()
            for route in result["routes"]:
                if route["target_agent"] is None:
                    self.events.add("error", f"{route['task'].task_type} görevi gönderilemedi: "
                                             "müsait ajan yok (kapalı veya meşgul)")
            self.poll_once()
            self.events.add("run", f"Dağıtım bitti: {result['sent']} gönderildi, "
                                   f"{result.get('waiting', 0)} bağımlılık bekliyor, "
                                   f"{result['failed']} başarısız")
            return {
                "requirement_id": result["requirement_id"],
                "llm": mode,
                "build_mode": build_mode,
                "master_usage": llm.usage() if callable(getattr(llm, "usage", None)) else None,
                "plan_parts": [p["name"] for p in plan["parts"]] if plan else [],
                "sent": result["sent"],
                "waiting": result.get("waiting", 0),
                "failed": result["failed"],
                "duration_ms": int((time.monotonic() - started) * 1000),
                "routes": [self._route_view(t, r) for t, r in zip(tasks, result["routes"])],
            }
        finally:
            self._run_lock.release()

    @staticmethod
    def _route_view(task: dict, route: dict) -> dict:
        selection = route.get("selection")
        return {
            "category": route["task"].task_type,
            "title": task.get("title", ""),
            "description": task.get("description", ""),
            "weights": task.get("weights") or {},
            "agent": route["target_agent"],
            "score": selection.score if selection else None,
            "candidates": [{"agent": c["agent_id"], "score": c["score"]}
                           for c in (selection.candidates if selection else [])],
            "status": route["send_status"],
            "error": route["error"],
            "waiting_for": route.get("waiting_for") or [],
        }

    def reset(self) -> dict:
        """Demo'yu sıfırlar: ajan kuyrukları ve görev geçmişi temizlenir."""
        cleared = self.clear_queues()
        with self._connect() as conn:
            conn.execute("DELETE FROM task_routing")
            conn.execute("DELETE FROM tasks")
            conn.execute("DELETE FROM requirements")
            conn.commit()
        self.poll_once()
        self.events.add("system", f"Demo sıfırlandı ({cleared} kuyruktaki görev temizlendi)")
        return {"cleared": cleared}

    def shutdown(self) -> None:
        self._stop.set()
        for local in self.local.values():
            local.stop()
        for server in self.extra_listeners.values():
            server.shutdown()
            server.server_close()
        self.extra_listeners.clear()
        if self.pool_worker is not None:
            self.pool_worker.stop()
            self.pool_worker = None
        if self.raif_worker is not None:
            self.raif_worker.stop()
            self.raif_worker = None
