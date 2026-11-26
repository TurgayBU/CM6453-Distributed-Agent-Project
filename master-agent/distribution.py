"""
Gerçek görev dağıtımı (S2-05).

Sprint 2'nin parçalarını tek akışta birleştirir:

    1. Ajan durumlarını yenile      (S2-06 agent_status.refresh_all -> GET /heartbeat)
    2. Aday ajanları DB'den oku     (S2-01 puanları, agent_registry)
    3. Her alt görev için ajan seç  (S2-04 select_agent, S2-03 ağırlıklarıyla)
    4. Görevi ajana gönder          (S2-08 protokolü, agent_client.HttpAgentClient)
    5. Sonucu DB'ye yaz             (db_writer.save_run -> requirements/tasks/task_routing)
    6. Görevi alan ajanı "busy" yap (agent_status.mark_busy)

S3-07: bağımlı görevler (ör. backend -> database) ilk turda gönderilmez,
"pending" olarak kaydedilir. Ajan sonucu (TASK_RESULT) gelince
handle_result() sonucu task_results tablosuna yazar ve bağımlılıkları
tamamlanan görevleri dispatch_ready() ile gönderir.
"""
import logging
from typing import Callable, Optional

from agent_registry import load_worker_agents
from agent_status import mark_busy, refresh_all
from db_writer import mark_dispatched, ready_tasks, save_run, save_task_result
from dispatcher import dispatch

logger = logging.getLogger(__name__)


def distribute(conn, requirement_text: str, tasks: list, send: Callable,
               endpoints: Optional[dict] = None, refresh: bool = True,
               config=None, agents: Optional[list] = None) -> dict:
    """Alt görevleri gerçek ajanlara dağıtır ve her şeyi DB'ye kaydeder.

    conn      : sqlite3 bağlantısı (schema.sql ile oluşturulmuş DB)
    tasks     : task_breakdown.break_down() çıktısı
    send      : send(agent_name, payload) -> bool (gerçekte HttpAgentClient)
    endpoints : {agent_name: url}; refresh=True ise önce /heartbeat ile
                durumlar güncellenir, ulaşılamayan ajan "offline" olur ve seçilmez.

    Döndürür: {"requirement_id", "routes", "sent", "waiting", "failed"}
    (waiting: S3-07, bağımlılığı bitmediği için bekleyen görev sayısı)
    agents    : aday ajanlar; verilmezse DB'deki worker ajanlar (ekip modunda "ekip").
    """
    if refresh and endpoints:
        statuses = refresh_all(conn, endpoints)
        logger.info("Ajan durumları: %s", statuses)

    if agents is None:
        agents = load_worker_agents(conn)
    routes = dispatch(tasks, send=send, agents=agents, config=config,
                      context={"requirement": requirement_text})
    requirement_id = save_run(conn, requirement_text, tasks, routes)

    sent = waiting = 0
    for r in routes:
        if r["send_status"] == "sent":
            mark_busy(conn, r["target_agent"])
            sent += 1
        elif r["send_status"] == "pending":
            waiting += 1
            logger.info("Görev bekliyor (%s): önce %s bitmeli",
                        r["task"].task_type, ", ".join(r.get("waiting_for") or []))
        else:
            logger.warning("Görev gönderilemedi (%s): %s", r["task"].task_type, r["error"])

    return {
        "requirement_id": requirement_id,
        "routes": routes,
        "sent": sent,
        "waiting": waiting,
        "failed": len(routes) - sent - waiting,
    }


def dispatch_ready(conn, send: Callable, requirement_id=None,
                   fail_on_dispatch_error: bool = True) -> list:
    """S3-07: bağımlılıkları 'done' olan bekleyen görevleri ajanlarına gönderir.
    Her göreve bağımlı olduğu görevlerin çıktıları `context` ile eklenir.
    Döndürür: [{"task_row_id", "task_id", "category", "agent_name", "send_status", "error"}]"""
    sent = []
    for item in ready_tasks(conn, requirement_id):
        error = None
        try:
            # payload'da artık bağımlı olduğu görevlerin çıktıları da var (context)
            ok = bool(send(item["agent_name"], item["payload"]))
            if not ok:
                error = "Gönderim başarısız oldu"
        except Exception as exc:  # gönderim hatası programı çökertmesin
            ok, error = False, str(exc)
        mark_dispatched(conn, item["routing_id"], ok, error, payload=item["payload"],
                        fail_dependents=fail_on_dispatch_error)
        if ok:
            mark_busy(conn, item["agent_name"])
        else:
            logger.warning("Bekleyen görev gönderilemedi (%s): %s", item["category"], error)
        sent.append({"task_row_id": item["task_row_id"], "task_id": item["task_id"],
                     "category": item["category"], "agent_name": item["agent_name"],
                     "send_status": "sent" if ok else "failed", "error": error})
    return sent


def handle_result(conn, message: dict, send: Callable, fail_dependents: bool = True,
                  fail_on_dispatch_error: bool = True) -> dict:
    """S3-07: ajandan gelen TASK_RESULT'ı kaydeder ve sırası gelen görevleri gönderir.
    fail_dependents=False (S4-05): başarısız görev yeniden denenecek, bağımlılar bekler.
    Döndürür: save_result() çıktısı + "dispatched" (dispatch_ready çıktısı)."""
    saved = save_task_result(conn, message, fail_dependents=fail_dependents)
    from conflict_resolution import plan_resolution, finalize_if_stopped
    category = conn.execute("SELECT category FROM tasks WHERE task_id=?", (message["task_id"],)).fetchone()[0]
    if category == "integration":
        plan_resolution(conn, message, saved["requirement_id"])
    saved["dispatched"] = dispatch_ready(conn, send, saved["requirement_id"],
                                         fail_on_dispatch_error=fail_on_dispatch_error)
    pending_reassign = (not fail_on_dispatch_error) and any(
        d["send_status"] == "failed" for d in saved["dispatched"]
    )
    if fail_dependents and not pending_reassign:
        finalize_if_stopped(conn, saved["requirement_id"])
    return saved
