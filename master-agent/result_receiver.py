"""
Master Agent: ajanlardan gelen görev sonuçlarını işler (S3-05).

Ajan görevi bitirince TASK_RESULT mesajını POST /api/results adresine gönderir
(requirements-service/server.py). Bu modül mesajı doğrular ve görevi veritabanında
"done" / "failed" yapar. Ayrıca TASK_TIMEOUT içinde sonucu gelmeyen görevleri
"failed" sayar.

    receive_result(conn, message)      -> {"recorded": True/False, ...}
    expire_overdue(conn, timeout_s)    -> zaman aşımına uğrayan görevler

Ajan sonucu ağ hatası yüzünden tekrar gönderebilir; aynı görev için ikinci sonuç
(ya da zaman aşımından sonra gelen geç sonuç) görevi değiştirmez, "recorded": False
ile yanıtlanır.

Not (S3-07 ile birleşince): sonuçların task_results tablosuna yazılması ve
bağımlı görevlerin gönderilmesi distribution.handle_result() ile yapılır;
ControlCenter.handle_result() bu modülü çağırdıktan sonra o adımı ekleyecek
tek yerdir.
"""
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared import protocol  # noqa: E402

FINISHED = ("done", "failed")


class ResultError(Exception):
    """Sonuç kabul edilemedi; `status` HTTP yanıt kodudur."""

    def __init__(self, message: str, status: int = 400, not_yet_sent: bool = False) -> None:
        super().__init__(message)
        self.status = status
        # S3-07: görev "pending" ve gönderimi henüz kaydedilmemiş olabilir
        # (ajan, Master kaydı bitirmeden sonucu gönderdi); çağıran bekletebilir
        self.not_yet_sent = not_yet_sent


POOL_AGENT = "ekip"              # team_pool.POOL_AGENT (döngüsel import olmasın diye burada)
POOL_MEMBER_PREFIX = "ekip/"     # team_pool.MEMBER_PREFIX


def receive_result(conn, message: dict) -> dict:
    """TASK_RESULT mesajını doğrular ve görevin durumunu günceller.

    Hatalı mesajda protocol.ProtocolError (400), bilinmeyen görevde ResultError(404),
    görevi başka ajana atanmışsa ya da görev gönderilmemişse ResultError(409) fırlatır.
    """
    msg = protocol.validate_message(message, expected_type=protocol.TASK_RESULT)
    row = conn.execute(
        """SELECT t.id, t.status, t.category, t.requirement_id, a.agent_name,
                  tr.id, tr.dispatch_status
           FROM tasks t
           LEFT JOIN task_routing tr ON tr.task_id = t.id
           LEFT JOIN agents a ON a.id = tr.agent_id
           WHERE t.task_id = ?
           ORDER BY tr.id DESC LIMIT 1""",
        (msg["task_id"],),
    ).fetchone()
    if row is None:
        raise ResultError(f"Görev bulunamadı: {msg['task_id']}", 404)
    task_row, task_status, category, requirement_id, assigned, routing_id, dispatch = row
    sender = msg["agent_name"]
    info = {"task_id": msg["task_id"], "category": category, "agent_name": assigned,
            "sender": sender,
            "requirement_id": requirement_id, "status": msg["status"],
            "files": sorted((msg.get("files") or {}).keys()),
            "summary": msg.get("summary") or "", "error": msg.get("error") or "",
            "duration_ms": msg.get("duration_ms")}

    if task_status in FINISHED:
        return {**info, "recorded": False, "status": task_status,
                "reason": f"Görev zaten '{task_status}'; tekrar ya da geç gelen sonuç yok sayıldı"}
    if assigned != sender:
        # Ekip modu: bilgisayar yük altında bir süre soramayınca bağlantısı koptu sanılıp görevi
        # başkasına verilmiş olabilir. İlk bilgisayarın sonucu geç de gelse geçerlidir: kabul
        # edilir, görev ona yazılır; diğerinin sonradan gelen sonucu yukarıda yok sayılır.
        pool_member = str(sender).startswith(POOL_MEMBER_PREFIX)
        pool_task = assigned == POOL_AGENT or str(assigned or "").startswith(POOL_MEMBER_PREFIX)
        sender_row = conn.execute("SELECT id FROM agents WHERE agent_name = ?", (sender,)).fetchone() \
            if pool_member and pool_task and dispatch == "sent" else None
        if sender_row is None:
            raise ResultError(f"Görev {sender} ajanına atanmadı (atanan: {assigned})", 409)
        conn.execute("UPDATE task_routing SET agent_id = ? WHERE id = ?", (sender_row[0], routing_id))
        info.update(agent_name=sender, took_over_from=assigned)
    if dispatch != "sent":
        raise ResultError(f"Görev ajana gönderilmemiş (gönderim durumu: {dispatch})", 409,
                          not_yet_sent=(dispatch == "pending"))

    conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (msg["status"], task_row))
    if msg["status"] == "failed":
        conn.execute("UPDATE task_routing SET error_message = ? WHERE id = ?",
                     (msg.get("error") or "Ajan görevi tamamlayamadı", routing_id))
    conn.commit()
    return {**info, "recorded": True}


def _parse(ts: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def expire_overdue(conn, timeout_s: float, now: Optional[datetime] = None,
                   skip: Optional[set] = None) -> list[dict]:
    """Gönderilmesinin üzerinden `timeout_s` saniye geçtiği hâlde sonucu gelmeyen
    (in_progress) görevleri "failed" yapar. task_routing.sent_at yerel saatle
    yazılır (db_writer), karşılaştırma da yerel saatle yapılır.
    skip (S4-04): atlanacak görev satırları (tasks.id); ör. kod incelemesi süren görevler:
    ajan sonucunu göndermiştir, görev incelemeyi beklediği için in_progress'tir."""
    skip = skip or set()
    now = now or datetime.now()
    rows = conn.execute(
        """SELECT t.id, t.task_id, t.category, a.agent_name, tr.id, tr.sent_at
           FROM tasks t
           JOIN task_routing tr ON tr.task_id = t.id
           JOIN agents a ON a.id = tr.agent_id
           WHERE t.status = 'in_progress' AND tr.dispatch_status = 'sent'"""
    ).fetchall()
    expired = []
    for task_row, task_id, category, agent, routing_id, sent_at in rows:
        sent = _parse(sent_at)
        if sent is None or task_row in skip:
            continue
        sent = sent.replace(tzinfo=None) if sent.tzinfo is None else sent.astimezone().replace(tzinfo=None)
        if (now - sent).total_seconds() < timeout_s:
            continue
        error = f"Zaman aşımı: {int(timeout_s)} sn içinde ajandan sonuç gelmedi"
        conn.execute("UPDATE tasks SET status = 'failed' WHERE id = ?", (task_row,))
        conn.execute("UPDATE task_routing SET error_message = ? WHERE id = ?", (error, routing_id))
        expired.append({"task_id": task_id, "category": category, "agent_name": agent,
                        "error": error})
    if expired:
        conn.commit()
    return expired
