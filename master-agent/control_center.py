"""
Kontrol merkezi: tüm sistemi tek süreçte yönetir (start.py ve web paneli için).

- Yerel worker ajanları başlatır / durdurur (agent_server.py)
- Ajanların /heartbeat adresini sürekli yoklar, durum değişikliklerini DB'ye yazar
- Panelden gelen gereksinimi böler ve gerçek HTTP ile ajanlara dağıtır (S2-05)
- Her protokol mesajını (TASK_ASSIGN, TASK_ACK, durum değişimi) bir olay
  akışına kaydeder; panel bu akışı canlı gösterir
"""
import logging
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

from shared import config  # noqa: E402
from agent_client import DispatchError, HttpAgentClient  # noqa: E402
from agent_status import check_agent, update_status  # noqa: E402
from distribution import distribute  # noqa: E402
from task_breakdown import break_down  # noqa: E402
from agent_server import WorkerAgent, make_server  # noqa: E402

logger = logging.getLogger(__name__)

LOCAL_HOSTS = ("localhost", "127.0.0.1")
WORKER_CATEGORIES = ("frontend", "backend", "database", "testing")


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
    """Bu bilgisayarda çalışan bir worker ajan sunucusu."""

    def __init__(self, name: str, category: str, model: Optional[str], url: str) -> None:
        self.name, self.category, self.model, self.url = name, category, model, url
        self.port = urlparse(url).port
        self.agent: Optional[WorkerAgent] = None
        self.server = None

    @property
    def running(self) -> bool:
        return self.server is not None

    def start(self) -> None:
        if self.running:
            return
        self.agent = WorkerAgent(self.name, self.category, model_name=self.model)
        self.server = make_server(self.agent, "0.0.0.0", self.port)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if not self.running:
            return
        self.server.shutdown()
        self.server.server_close()
        self.server = None
        self.agent = None

    def queue_size(self) -> int:
        return len(self.agent.list_tasks()) if self.agent else 0


class _LoggingClient(HttpAgentClient):
    """HttpAgentClient + her mesajı olay akışına yazar."""

    def __init__(self, events: EventLog, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.events = events

    def send(self, target_agent: str, payload: dict) -> bool:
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


class ControlCenter:
    def __init__(self, db_path: Path, endpoints: Optional[dict] = None,
                 poll_interval: float = 2.0, llm_factory: Optional[Callable] = None) -> None:
        self.db_path = Path(db_path)
        self.endpoints = dict(endpoints if endpoints is not None else config.AGENT_ENDPOINTS)
        self.poll_interval = poll_interval
        self.events = EventLog()
        self.local: dict[str, LocalAgent] = {}
        self.status: dict[str, str] = {}
        self.last_seen: dict[str, str] = {}
        self._llm_factory = llm_factory
        self._run_lock = threading.Lock()
        self._stop = threading.Event()
        self._poller: Optional[threading.Thread] = None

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
    def start_local_agents(self) -> list[str]:
        """AGENT_ENDPOINTS'te adresi localhost olan ajanları bu bilgisayarda başlatır.
        Başka bilgisayardaki (Tailscale) ajanlara dokunmaz, sadece yoklar."""
        info = self._agent_rows()
        started = []
        for name, url in self.endpoints.items():
            if urlparse(url).hostname not in LOCAL_HOSTS:
                self.events.add("system", f"{name} uzak ajan olarak izleniyor ({url})", agent=name)
                continue
            category, model = info.get(name, (None, None))
            if category not in WORKER_CATEGORIES:
                continue
            local = LocalAgent(name, category, model, url)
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
        return dict(self.status)

    def start_polling(self) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self.poll_once()
                except Exception as exc:  # izleme döngüsü hiçbir hatada durmasın
                    logger.warning("Heartbeat yoklaması başarısız: %s", exc)
                self._stop.wait(self.poll_interval)
        self._poller = threading.Thread(target=loop, daemon=True)
        self._poller.start()

    # ---------- LLM ----------
    def llm_status(self) -> dict:
        from llm_client import OllamaClient
        client = OllamaClient(model=config.MASTER_MODEL, base_url=config.OLLAMA_HOST)
        return {"ollama": client.health_check(), "model": config.MASTER_MODEL}

    def _make_llm(self, mode: str):
        if self._llm_factory:
            return self._llm_factory(mode)
        if mode == "ollama":
            from llm_client import OllamaClient
            return OllamaClient(model=config.MASTER_MODEL, base_url=config.OLLAMA_HOST,
                                timeout=config.OLLAMA_TIMEOUT)
        from main import MockLLM
        return MockLLM()

    # ---------- görev dağıtımı ----------
    def run(self, requirement: str, mode: str = "mock") -> dict:
        """Gereksinimi böler, ajanlara dağıtır, sonucu döndürür."""
        text = " ".join(str(requirement or "").split())
        if len(text) < getattr(config, "MIN_REQUIREMENT_LENGTH", 10):
            raise ValueError("Gereksinim en az 10 karakter olmalı.")
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Şu anda başka bir gereksinim işleniyor, biraz bekleyin.")
        started = time.monotonic()
        try:
            llm_label = "Ollama" if mode == "ollama" else "sahte LLM"
            self.events.add("run", f"Yeni gereksinim alındı ({llm_label}): {text[:80]}")
            tasks = break_down(self._make_llm(mode), text)
            self.events.add("run", f"Gereksinim {len(tasks)} alt göreve bölündü")
            client = _LoggingClient(self.events, self.endpoints, timeout=config.DISPATCH_TIMEOUT)
            with self._connect() as conn:
                result = distribute(conn, text, tasks, send=client, endpoints=self.endpoints,
                                    config=config)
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
