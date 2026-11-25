"""
Master <-> Worker Agent iletişim protokolü (S2-08).

Tüm mesajlar JSON nesnesidir ve HTTP üzerinden taşınır. Her mesajda
`type` ve `protocol_version` alanları bulunur.

Mesaj tipleri
-------------
TASK_ASSIGN  (Master -> Agent)  POST {agent_url}/task
    Bir alt görevi ajana atar.
TASK_ACK     (Agent -> Master)  /task isteğinin yanıtı
    Ajan görevi kabul etti mi (accepted=True) ya da neden reddetti (reason).
HEARTBEAT    (Agent -> Master)  GET {agent_url}/heartbeat yanıtı
    Ajan ayakta mı, durumu (online/busy) ve elindeki görev.
TASK_RESULT  (Agent -> Master)  POST {master_url}/api/results  (S3-05)
    Ajan görevi kendi LLM'iyle çalıştırdıktan sonra sonucu bildirir:
    status (done/failed), üretilen dosyalar (files), özet, hata.

İsteğe bağlı alanlar (S3-05; eski mesajlar bunlar olmadan da geçerlidir):
    TASK_ASSIGN.context  {"requirement": "...", "llm": "ollama"|"mock",
                          "files": {"database/schema.sql": "..."}}
                         Ajanın görevi çalıştırırken ihtiyaç duyduğu bilgi;
                         S3-07 önceki görevlerin çıktılarını "files" içinde gönderir.
    TASK_RESULT.files    {"backend/app.py": "kod"}  üretilen dosyalar (yol -> içerik)
    TASK_RESULT.summary, attempts, model_name, details, started_at,
    finished_at, duration_ms

Bu modül yalnızca standart kütüphane kullanır; hem Master Agent hem de
worker ajanlar tarafından import edilir.
"""
from datetime import datetime, timezone
from typing import Any, Optional

PROTOCOL_VERSION = "1.0"

TASK_ASSIGN = "TASK_ASSIGN"
TASK_ACK = "TASK_ACK"
HEARTBEAT = "HEARTBEAT"
TASK_RESULT = "TASK_RESULT"

MESSAGE_TYPES = (TASK_ASSIGN, TASK_ACK, HEARTBEAT, TASK_RESULT)
# S4-04: "review" görevleri tasks tablosunda değil code_reviews'ta tutulur; Master her kod
# görevinin çıktısını review ajanına TASK_ASSIGN(category="review") ile gönderir.
WORKER_CATEGORIES = ("frontend", "backend", "database", "testing", "integration", "review")
AGENT_STATUSES = ("online", "busy", "offline")
RESULT_STATUSES = ("done", "failed")

# Her mesaj tipinde bulunması zorunlu alanlar
REQUIRED_FIELDS = {
    TASK_ASSIGN: ("task_id", "category", "title", "description"),
    TASK_ACK: ("task_id", "agent_name", "accepted"),
    HEARTBEAT: ("agent_name", "status"),
    TASK_RESULT: ("task_id", "agent_name", "status"),
}


class ProtocolError(ValueError):
    """Mesaj protokole uymuyor (eksik alan, bilinmeyen tip, geçersiz değer)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _base(msg_type: str) -> dict:
    return {"type": msg_type, "protocol_version": PROTOCOL_VERSION, "timestamp": _now()}


def make_task_assign(task_id: str, category: str, title: str, description: str,
                     weights: Optional[dict] = None, requirement_id: Any = None,
                     context: Optional[dict] = None) -> dict:
    """Master'ın ajana gönderdiği görev atama mesajı.

    context (S3-05/S3-07, isteğe bağlı): görevi çalıştırmak için gereken bilgi, ör.
        {"requirement": "...", "llm": "ollama"|"mock",
         "files": {"database/schema.sql": "CREATE ..."},
         "outputs": {"database": {"status": "done", "file_path": ..., "summary": ...}}}
    """
    msg = _base(TASK_ASSIGN)
    msg.update({
        "task_id": str(task_id),
        "category": category,
        "title": title,
        "description": description,
        "weights": dict(weights or {}),
        "requirement_id": requirement_id,
    })
    if context:
        msg["context"] = dict(context)
    return validate_message(msg)


def make_task_ack(task_id: str, agent_name: str, accepted: bool, reason: str = "") -> dict:
    """Ajanın görev atamasına verdiği yanıt."""
    msg = _base(TASK_ACK)
    msg.update({
        "task_id": str(task_id),
        "agent_name": agent_name,
        "accepted": bool(accepted),
        "reason": reason,
    })
    return validate_message(msg)


def make_heartbeat(agent_name: str, status: str, category: Optional[str] = None,
                   current_task: Optional[str] = None, model_name: Optional[str] = None) -> dict:
    """Ajanın 'ayaktayım' mesajı."""
    msg = _base(HEARTBEAT)
    msg.update({
        "agent_name": agent_name,
        "status": status,
        "category": category,
        "current_task": current_task,
        "model_name": model_name,
    })
    return validate_message(msg)


def make_task_result(task_id: str, agent_name: str, status: str,
                     output: str = "", error: str = "", files: Optional[dict] = None,
                     summary: str = "", attempts: Optional[int] = None,
                     model_name: Optional[str] = None, details: Optional[dict] = None,
                     started_at: Optional[str] = None, finished_at: Optional[str] = None,
                     duration_ms: Optional[int] = None) -> dict:
    """Ajanın görevi çalıştırdıktan sonra Master'a gönderdiği sonuç mesajı (S3-05).

    files   : {"backend/app.py": "kod"}; ajanlar diski paylaşmadığı için üretilen
              dosyalar mesajın içinde taşınır, Master ortak klasöre yazar (S3-06).
    details : role özel ek bilgi (ör. backend için endpoint listesi, testing için
              geçen/kalan test sayısı).
    """
    msg = _base(TASK_RESULT)
    msg.update({
        "task_id": str(task_id),
        "agent_name": agent_name,
        "status": status,
        "output": output,
        "error": error,
        "files": dict(files or {}),
        "summary": summary,
        "attempts": attempts,
        "model_name": model_name,
        "details": dict(details or {}),
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
    })
    return validate_message(msg)


def validate_message(msg: Any, expected_type: Optional[str] = None) -> dict:
    """Mesajın protokole uygunluğunu kontrol eder; uygunsa mesajı aynen döndürür.

    Uygun değilse `ProtocolError` fırlatır.
    """
    if not isinstance(msg, dict):
        raise ProtocolError("Mesaj bir JSON nesnesi (dict) olmalı.")
    msg_type = msg.get("type")
    if msg_type not in MESSAGE_TYPES:
        raise ProtocolError(f"Bilinmeyen mesaj tipi: {msg_type!r}")
    if expected_type and msg_type != expected_type:
        raise ProtocolError(f"Beklenen mesaj tipi {expected_type}, gelen {msg_type}")
    if msg.get("protocol_version") != PROTOCOL_VERSION:
        raise ProtocolError(
            f"Desteklenmeyen protokol sürümü: {msg.get('protocol_version')!r} "
            f"(beklenen {PROTOCOL_VERSION})"
        )

    missing = [f for f in REQUIRED_FIELDS[msg_type] if msg.get(f) in (None, "")]
    if missing:
        raise ProtocolError(f"{msg_type} mesajında eksik alan(lar): {', '.join(missing)}")

    if msg_type == TASK_ASSIGN:
        if msg["category"] not in WORKER_CATEGORIES:
            raise ProtocolError(f"Geçersiz görev kategorisi: {msg['category']!r}")
        weights = msg.get("weights") or {}
        if not isinstance(weights, dict):
            raise ProtocolError("'weights' bir nesne olmalı.")
        if not isinstance(msg.get("context") or {}, dict):
            raise ProtocolError("'context' bir nesne olmalı.")
    elif msg_type == TASK_ACK:
        if not isinstance(msg["accepted"], bool):
            raise ProtocolError("'accepted' true/false olmalı.")
    elif msg_type == HEARTBEAT:
        if msg["status"] not in AGENT_STATUSES:
            raise ProtocolError(f"Geçersiz ajan durumu: {msg['status']!r}")
    elif msg_type == TASK_RESULT:
        if msg["status"] not in RESULT_STATUSES:
            raise ProtocolError(f"Geçersiz sonuç durumu: {msg['status']!r}")
        files = msg.get("files") or {}
        if not isinstance(files, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
            raise ProtocolError("'files' {dosya yolu: içerik} biçiminde metinlerden oluşmalı.")
        if not isinstance(msg.get("details") or {}, dict):
            raise ProtocolError("'details' bir nesne olmalı.")
    return msg
