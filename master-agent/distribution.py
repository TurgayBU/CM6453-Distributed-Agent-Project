"""
Gerçek görev dağıtımı (S2-05).

Sprint 2'nin parçalarını tek akışta birleştirir:

    1. Ajan durumlarını yenile      (S2-06 agent_status.refresh_all -> GET /heartbeat)
    2. Aday ajanları DB'den oku     (S2-01 puanları, agent_registry)
    3. Her alt görev için ajan seç  (S2-04 select_agent, S2-03 ağırlıklarıyla)
    4. Görevi ajana gönder          (S2-08 protokolü, agent_client.HttpAgentClient)
    5. Sonucu DB'ye yaz             (db_writer.save_run -> requirements/tasks/task_routing)
    6. Görevi alan ajanı "busy" yap (agent_status.mark_busy)
"""
import logging
from typing import Callable, Optional

from agent_registry import load_worker_agents
from agent_status import mark_busy, refresh_all
from db_writer import save_run
from dispatcher import dispatch

logger = logging.getLogger(__name__)


def distribute(conn, requirement_text: str, tasks: list, send: Callable,
               endpoints: Optional[dict] = None, refresh: bool = True,
               config=None) -> dict:
    """Alt görevleri gerçek ajanlara dağıtır ve her şeyi DB'ye kaydeder.

    conn      : sqlite3 bağlantısı (schema.sql ile oluşturulmuş DB)
    tasks     : task_breakdown.break_down() çıktısı
    send      : send(agent_name, payload) -> bool (gerçekte HttpAgentClient)
    endpoints : {agent_name: url}; refresh=True ise önce /heartbeat ile
                durumlar güncellenir, ulaşılamayan ajan "offline" olur ve seçilmez.

    Döndürür: {"requirement_id", "routes", "sent", "failed"}
    """
    if refresh and endpoints:
        statuses = refresh_all(conn, endpoints)
        logger.info("Ajan durumları: %s", statuses)

    agents = load_worker_agents(conn)
    routes = dispatch(tasks, send=send, agents=agents, config=config)
    requirement_id = save_run(conn, requirement_text, tasks, routes)

    sent = 0
    for r in routes:
        if r["send_status"] == "sent":
            mark_busy(conn, r["target_agent"])
            sent += 1
        else:
            logger.warning("Görev gönderilemedi (%s): %s", r["task"].task_type, r["error"])

    return {
        "requirement_id": requirement_id,
        "routes": routes,
        "sent": sent,
        "failed": len(routes) - sent,
    }
