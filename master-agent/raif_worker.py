"""RAIF DGX'i ekip modunda bir ekip bilgisayarı yapar (Sprint 5).

Master'ın içinde çalışır ve diğer bilgisayarlar gibi ekibe katılır: adı 'raif-dgx', modeli
qwen3:30b-a3b. Yalnızca ayarlardaki görev türlerini alır (varsayılan: backend) ve bu türlerde
boştaysa öncelik onundur (team_pool). Aldığı görevi raif_task_job ile DGX'te GPU işi olarak
çalıştırır; sonucu diğer bilgisayarlar gibi Master'a teslim eder.

Kural: RAIF yoksa sistem eskisi gibi akar.
- Ayar dosyası yoksa ya da giriş yapılamıyorsa ekibe hiç katılmaz (5 dk'da bir yeniden dener).
- İş başarısız olursa (ulaşılamadı, zaman aşımı, model görevi bitiremedi) görevi geri bırakır:
  görev ortak sıranın başına döner ve ekipteki başka bilgisayar alır.
- Altyapı hatasından sonra ekipten çıkar, bir süre sonra yeniden dener.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime
from typing import Callable, Optional

import raif_client
import raif_task_job

logger = logging.getLogger(__name__)
NAME = "raif-dgx"
PLATFORM = "RAIF DGX Spark"
POLL_SECONDS = 2.0
RECHECK_SECONDS = 300.0


class _Agent:
    """task_runner._to_message'ın beklediği alanlar."""

    def __init__(self, name, model_name):
        self.name, self.model_name = name, model_name


class RaifWorker:
    def __init__(self, control, conf: dict, run_job: Optional[Callable] = None,
                 login_check: Optional[Callable] = None, poll_seconds: float = POLL_SECONDS,
                 recheck_seconds: float = RECHECK_SECONDS, threaded: bool = True):
        self.control = control
        self.conf = conf
        self.kinds = [k for k in conf.get("tasks") or [] if k in raif_task_job.ROLE_FILES]
        # öncelikli türler (backend): boştaysa bunlar hep DGX'e; diğerlerini boşta kalmasın diye alır
        self.prefer = [k for k in conf.get("priority_tasks", ["backend"]) or [] if k in self.kinds]
        self.model = conf["model"]
        self.agent_name = "ekip/" + NAME
        self._run_job = run_job or raif_client.run_job
        self._login_check = login_check or self._login
        self.poll_seconds, self.recheck_seconds = poll_seconds, recheck_seconds
        self.threaded = threaded   # görev ayrı iş parçacığında: o sürerken üye sormaya (varlık sinyali) devam eder
        self.available = False
        self.next_check = 0.0
        self.current: Optional[dict] = None
        self.error: Optional[str] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---------- yaşam döngüsü ----------
    def start(self) -> None:
        if not self.kinds:
            return
        self._thread = threading.Thread(target=self._loop, name="raif-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        if self.available:
            self.control.pool_leave(NAME)
        self.available = False

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _login(self) -> None:
        raif_client.RaifClient(self.conf["url"], self.conf["username"], self.conf["password"],
                               self.conf["project_id"]).login()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001  döngü hiçbir hatada durmasın
                logger.exception("RAIF üyesi")
            self._stop.wait(self.poll_seconds)

    # ---------- bir tur ----------
    def poll_once(self, now: Optional[float] = None) -> Optional[dict]:
        now = time.monotonic() if now is None else now
        if not self.available:
            if now < self.next_check:
                return None
            try:
                self._login_check()
            except Exception as exc:  # noqa: BLE001  RAIF yok: ekibe katılmadan devam
                self.error = str(exc)
                self.next_check = now + self.recheck_seconds
                logger.info("RAIF DGX ekibe katılmadı: %s", exc)
                return None
            self.available, self.error = True, None
        busy = self.current is not None
        resp = self.control.pool_next(NAME, self.model, platform=PLATFORM, busy=busy, kinds=self.kinds,
                                         prefer=self.prefer or None)
        task = resp.get("task") if resp.get("team_mode") else None
        if task and not busy:
            self.current = task
            if self.threaded:
                threading.Thread(target=self._execute, args=(task,), name="raif-task", daemon=True).start()
            else:
                self._execute(task)
        return task

    # ---------- görev ----------
    def execute(self, task: dict) -> None:
        """Görevi DGX'te çalıştırır; başarılıysa sonucu teslim eder, değilse geri bırakır."""
        from task_runner import TaskRunner
        started_at = datetime.now().isoformat(timespec="seconds")
        t0 = time.monotonic()
        category = str(task.get("category") or "")
        info: dict = {}
        notes: list = []

        def say(msg):
            notes.append(msg)
            self.control.events.add("run", msg, agent=self.agent_name, task_id=task.get("task_id"))

        out = None
        try:
            stem = f"cm_task_{category}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:4]}"
            payload = {k: task.get(k) for k in ("task_id", "category", "title", "description", "weights")}
            code = raif_task_job.build(category, payload, dict(task.get("context") or {}), self.model, stem,
                                       num_ctx=int(self.conf["num_ctx"]))
            raw = self._run_job(self.conf, code, stem, say, what=f"{category} sonucu",
                                timeout_min=float(self.conf.get("task_timeout_min") or 20), info=info,
                                extra_outputs=())
            out = json.loads(raw) if raw else None
        except Exception as exc:  # noqa: BLE001
            info["error"] = f"RAIF görevi hazırlanamadı: {exc}"
        reason = None
        if out is None:
            reason = info.get("error") or "DGX'ten sonuç alınamadı"
            self.available = False   # altyapı sorunu: ekipten çık, sonra yeniden dene
            self.next_check = time.monotonic() + self.recheck_seconds
            self.error = reason
        elif out.get("status") != "done":
            reason = (out.get("raif_error") or out.get("error") or "görev bitirilemedi").splitlines()[-1][:200]
        if reason:
            self.control.pool_giveback(NAME, task.get("task_id"), reason)
            if not self.available:
                self.control.pool_leave(NAME)
            return
        out["raif_job"] = info.get("job")
        runner = TaskRunner(_Agent(self.agent_name, self.model))
        message = runner._to_message(task["task_id"], out, started_at, t0)
        self.control.handle_result(message)

    def _execute(self, task: dict) -> None:
        try:
            self.execute(task)
        except Exception as exc:  # noqa: BLE001
            logger.exception("RAIF görevi")
            try:
                self.control.pool_giveback(NAME, task.get("task_id"), f"beklenmeyen hata: {exc}")
            except Exception:  # noqa: BLE001
                pass
        finally:
            self.current = None

    def status(self) -> dict:
        return {"name": NAME, "model": self.model, "kinds": self.kinds, "prefer": self.prefer, "available": self.available,
                "error": self.error, "current": (self.current or {}).get("title")}
