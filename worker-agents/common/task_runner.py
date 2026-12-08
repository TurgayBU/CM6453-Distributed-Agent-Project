"""
Worker ajan görev çalıştırıcısı (S3-05: Master <-> Agent iletişim akışı).

Ajan sunucusu (agent_server.py) görevi kuyruğa alır ve TASK_ACK döner. Bu
modüldeki TaskRunner arka planda kuyruğu sırayla işler:

    görevi al -> rolün prompt'unu kur -> ajanın modelini çağır
             -> çıktıyı kontrol et -> TASK_RESULT gönder -> görevi kuyruktan çıkar

Rol dosyaları
-------------
Her ajan rolü worker-agents/<kategori>-agent/role.py dosyasındadır
(S3-01..S3-04). Döngü rolü iki şekilde çalıştırabilir:

1. Rol `run(task, context, llm) -> dict` sunuyorsa doğrudan onu çağırır
   (ör. backend-agent/role.py). Dönen sözlük:
       {"status": "done"|"failed", "files": {"yol": "içerik"},
        "summary": "...", "error": "...", "attempts": n, ...ek alanlar}
   Ek alanlar (ör. "endpoints") TASK_RESULT içindeki "details"e konur.

2. Rol yalnızca şunları sunuyorsa ortak döngü (run_with_retries) kullanılır:
       OUTPUT_FILE = "database/schema.sql"
       build_prompt(task, context, previous_error=None) -> str
       validate(code, context) -> .ok / .reason / .details alanlı nesne ya da bool
   Kontrolden geçmeyen cevapta sebep modele söylenip yeniden denenir.

LLM modu
--------
TASK_ASSIGN.context["llm"] == "mock" ise (panelde "Sahte LLM" seçildiğinde) görev
LLM çağrılmadan kısa bir beklemeyle "done" sayılır; böylece iletişim akışı
Ollama olmadan da uçtan uca denenebilir. Sonuç özeti bunun simülasyon olduğunu
açıkça yazar. Varsayılan mod "ollama"dır.
"""
import importlib.util
import inspect
import json
import logging
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

COMMON = Path(__file__).resolve().parent
ROOT = COMMON.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(COMMON))

from shared import config, protocol  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_MOCK_DELAY = 2.0      # sn; sahte modda panelde "Devam ediyor" görünsün
DELIVERY_RETRIES = 5          # Master'a ulaşılamazsa kaç kez daha denensin (1+2+4+8+16 sn)
DELIVERY_TIMEOUT = 30         # sn; Master sonucu kaydedip sıradaki görevleri gönderene kadar bekler
LLM_TIMEOUT = 600             # sn; bir cevap yavaş makinede 30-300 sn sürebilir. Aynı Ollama'yı
                              # paylaşan ajanlarda (tek bilgisayar, tam_deneme) istek sırada da
                              # bekler: 300 sn'de frontend/testing boşuna zaman aşımına düşüyordu.
                              # Görevin toplam sınırı config.TASK_TIMEOUT (15 dk) ayrıca geçerli.
RESULT_KEYS = {"status", "files", "summary", "error", "attempts", "output"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- roller
def role_path(category: str, root: Path = ROOT) -> Path:
    return Path(root) / "worker-agents" / f"{category}-agent" / "role.py"


def load_role(category: str, root: Path = ROOT):
    """worker-agents/<kategori>-agent/role.py dosyasını yükler; yoksa None döner."""
    path = role_path(category, root)
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"{category}_agent_role", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def generate_code(llm: Any, prompt: str) -> str:
    """Kod üretirken JSON zorlaması kapalı olmalı (llm_client varsayılanı json_mode=True)."""
    try:
        params = inspect.signature(llm.generate).parameters
    except (TypeError, ValueError):
        params = {}
    if "json_mode" in params:
        return llm.generate(prompt, json_mode=False)
    return llm.generate(prompt)


def _check(result: Any) -> tuple[bool, str, dict]:
    """validate() çıktısını (ok, sebep, ayrıntı) biçimine çevirir."""
    if isinstance(result, bool):
        return result, "" if result else "çıktı kontrolden geçmedi", {}
    ok = bool(getattr(result, "ok", False))
    reason = getattr(result, "reason", "") or ("" if ok else "çıktı kontrolden geçmedi")
    return ok, reason, dict(getattr(result, "details", None) or {})


def run_with_retries(role, task: dict, context: dict, llm: Any,
                     max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> dict:
    """run() fonksiyonu olmayan roller için ortak döngü (build_prompt + validate)."""
    from codegen import extract_code

    output_file = getattr(role, "OUTPUT_FILE", None)
    if not output_file:
        raise AttributeError("rolde OUTPUT_FILE tanımlı değil")
    language = "python" if output_file.endswith(".py") else "text"
    accepts_error = "previous_error" in inspect.signature(role.build_prompt).parameters

    previous_error, code = None, ""
    for attempt in range(1, max_attempts + 1):
        prompt = (role.build_prompt(task, context, previous_error=previous_error)
                  if accepts_error else role.build_prompt(task, context))
        try:
            raw = generate_code(llm, prompt)
        except Exception as exc:  # Ollama kapalı / zaman aşımı: tekrar denemek fayda etmez
            return {"status": "failed", "files": {}, "attempts": attempt,
                    "error": f"LLM çağrısı başarısız: {exc}", "summary": ""}
        code = extract_code(raw, language=language)
        ok, reason, details = _check(role.validate(code, context))
        if ok:
            return {"status": "done", "files": {output_file: code}, "attempts": attempt,
                    "error": "", "summary": details.pop("summary", ""), **details}
        previous_error = reason
    return {"status": "failed", "files": {output_file: code} if code else {},
            "attempts": max_attempts, "summary": "",
            "error": f"{max_attempts} denemede geçerli çıktı üretilemedi; son sebep: {previous_error}"}


def run_role(role, task: dict, context: dict, llm: Any) -> dict:
    if callable(getattr(role, "run", None)):
        return role.run(task, context, llm)
    if callable(getattr(role, "build_prompt", None)) and callable(getattr(role, "validate", None)):
        return run_with_retries(role, task, context, llm)
    raise AttributeError("rol dosyasında run() ya da build_prompt() + validate() yok")


def ollama_llm_factory(base_url: str, timeout: float = LLM_TIMEOUT) -> Callable:
    """Ajanın modeli için Ollama istemcisi üreten fonksiyon döndürür."""
    def factory(model: Optional[str]):
        if not model:
            raise ValueError("ajanın modeli tanımlı değil (agent_server.py --model)")
        sys.path.insert(0, str(ROOT / "master-agent"))
        from llm_client import OllamaClient
        # Master gibi: qwen3.5 gibi modellerde düşünme modu kapalı (config.OLLAMA_THINK).
        # Açıkken her görev dakikalar sürer; model puanları da düşünme kapalıyken ölçüldü.
        return OllamaClient(model=model, base_url=base_url, timeout=timeout,
                            think=getattr(config, "OLLAMA_THINK", None))
    return factory


# ---------------------------------------------------------------- çalıştırıcı
class TaskRunner:
    """Ajanın kuyruğundaki görevleri arka planda sırayla çalıştırır."""

    def __init__(self, agent, master_url: Optional[str] = None,
                 llm_factory: Optional[Callable] = None,
                 role_loader: Callable = load_role,
                 post: Optional[Callable] = None,
                 mock_delay: float = DEFAULT_MOCK_DELAY,
                 delivery_retries: int = DELIVERY_RETRIES,
                 retry_wait: float = 1.0,
                 on_result: Optional[Callable[[dict], None]] = None) -> None:
        self.agent = agent
        self.results_url = master_url.rstrip("/") + "/api/results" if master_url else None
        self.llm_factory = llm_factory
        self.role_loader = role_loader
        self._post = post
        self.mock_delay = mock_delay
        self.delivery_retries = delivery_retries
        self.retry_wait = retry_wait
        self.on_result = on_result
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---- tek görev
    def execute(self, message: dict) -> dict:
        """TASK_ASSIGN mesajını çalıştırır ve TASK_RESULT mesajı döndürür. Hiç istisna
        fırlatmaz: her hata "failed" sonucuna ve okunabilir bir sebebe dönüşür."""
        started_at, t0 = _now(), time.monotonic()
        context = dict(message.get("context") or {})
        task = {k: message.get(k) for k in ("task_id", "category", "title", "description", "weights")}
        try:
            if context.get("llm") == "mock":
                if self.mock_delay:
                    self._stop.wait(self.mock_delay)
                out = {"status": "done", "files": {}, "attempts": 1, "error": "",
                       "summary": "Sahte LLM modu: görev çalıştırılmadı, yalnızca "
                                  "iletişim akışı denendi"}
            else:
                role_category = task.get("category") or self.agent.category
                role = self.role_loader(role_category)
                if role is None:
                    out = {"status": "failed", "files": {}, "summary": "",
                           "error": f"{role_category} rolü henüz yazılmadı "
                                    f"(worker-agents/{role_category}-agent/role.py)"}
                else:
                    if self.llm_factory is None:
                        raise RuntimeError("LLM istemcisi tanımlı değil")
                    llm = self.llm_factory(self.agent.model_name)
                    out = run_role(role, task, context, llm)
                    if callable(getattr(llm, "usage", None)) and isinstance(out, dict):
                        out["llm_usage"] = llm.usage()  # token sayıları ve süreler (rapor)
        except Exception as exc:  # rol ya da LLM hatası ajanı durdurmasın
            logger.exception("%s görevi çalıştırılamadı: %s", self.agent.name, task["task_id"])
            out = {"status": "failed", "files": {}, "summary": "",
                   "error": f"Görev çalıştırılırken hata: {exc}"}
        return self._to_message(message["task_id"], out, started_at, t0)

    def _to_message(self, task_id: str, out: dict, started_at: str, t0: float) -> dict:
        status = out.get("status") if out.get("status") in protocol.RESULT_STATUSES else "failed"
        files = {str(k): str(v) for k, v in (out.get("files") or {}).items()}
        error = str(out.get("error") or "")
        if status == "failed" and not error:
            error = "rol başarısız sonuç döndürdü (sebep yok)"
        details = {k: v for k, v in out.items() if k not in RESULT_KEYS}
        details = json.loads(json.dumps(details, default=str))  # HTTP ile gidebilsin
        try:
            return protocol.make_task_result(
                task_id, self.agent.name, status,
                output=str(out.get("output") or ""), error=error, files=files,
                summary=str(out.get("summary") or ""), attempts=out.get("attempts"),
                model_name=self.agent.model_name, details=details,
                started_at=started_at, finished_at=_now(),
                duration_ms=int((time.monotonic() - t0) * 1000),
            )
        except protocol.ProtocolError as exc:  # ör. JSON'a çevrilemeyen ayrıntılar
            return protocol.make_task_result(task_id, self.agent.name, "failed",
                                             error=f"Sonuç mesajı oluşturulamadı: {exc}",
                                             model_name=self.agent.model_name)

    # ---- Master'a bildirim
    def deliver(self, result: dict) -> bool:
        """TASK_RESULT'ı Master'a gönderir. Başarılıysa True.

        Ağ hatasında, 5xx'te ve 404'te bekleyerek yeniden dener. 404: Master görevi
        henüz DB'ye yazmamış olabilir (görev, dağıtım bitmeden hızlıca bittiyse).
        Diğer 4xx (ör. 409: görev başka ajana atanmış) kesin rettir, tekrar denenmez."""
        if not self.results_url:
            logger.info("%s: Master adresi yok, sonuç yalnızca ajanda tutuluyor (%s)",
                        self.agent.name, result["task_id"])
            return False
        post = self._post
        if post is None:
            import requests
            post = requests.post
        wait = self.retry_wait
        for attempt in range(1, self.delivery_retries + 2):
            try:
                r = post(self.results_url, json=result, timeout=DELIVERY_TIMEOUT)
                if 200 <= r.status_code < 300:
                    return True
                if r.status_code < 500 and r.status_code != 404:
                    logger.warning("Master sonucu reddetti (HTTP %s): %s",
                                   r.status_code, getattr(r, "text", "")[:200])
                    return False
                problem = f"HTTP {r.status_code}"
            except Exception as exc:
                problem = str(exc)
            logger.warning("Sonuç gönderilemedi (deneme %d): %s", attempt, problem)
            if attempt <= self.delivery_retries and not self._stop.wait(wait):
                wait *= 2
                continue
            break
        return False

    # ---- döngü
    def run_once(self, timeout: float = 0.5) -> Optional[dict]:
        """Kuyrukta görev varsa birini işler ve TASK_RESULT'ı döndürür."""
        message = self.agent.next_task(timeout)
        if message is None:
            return None
        logger.info("%s görevi çalıştırıyor: %s", self.agent.name, message["task_id"])
        result = self.execute(message)
        delivered = self.deliver(result)
        self.agent.finish_task(message["task_id"], result)
        logger.info("%s görevi bitirdi: %s -> %s (Master'a iletildi: %s)", self.agent.name,
                    message["task_id"], result["status"], delivered)
        if self.on_result:
            self.on_result(result)
        return result

    def start(self) -> threading.Thread:
        def loop():
            while not self._stop.is_set():
                try:
                    self.run_once()
                except Exception:  # döngü hiçbir hatada durmasın
                    logger.exception("Görev döngüsünde beklenmeyen hata")
                    self._stop.wait(1)
        self._thread = threading.Thread(target=loop, name=f"runner-{self.agent.name}", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
