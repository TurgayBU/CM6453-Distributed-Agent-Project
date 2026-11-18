"""S4-05: görev sırasında ajan kaybını algılama ve hata türünü DB'ye yazma."""
import sqlite3

from failure_types import AGENT_OFFLINE


def holding_tasks(conn):
    """Ajana gönderilmiş, sonucu gelmemiş görevler."""
    rows = conn.execute(
        """SELECT a.agent_name, t.id, t.task_id, t.category, tr.id
           FROM tasks t
           JOIN task_routing tr ON tr.task_id = t.id
           JOIN agents a ON a.id = tr.agent_id
           WHERE t.status = 'in_progress' AND tr.dispatch_status = 'sent'
             AND tr.id = (SELECT MAX(id) FROM task_routing WHERE task_id = t.id)"""
    ).fetchall()
    return [{"agent_name": r[0], "task_row": r[1], "task_id": r[2],
             "category": r[3], "routing_id": r[4]} for r in rows]


class OfflineTracker:
    """Görev tutan ajan art arda `threshold` yoklamada offline ise kayıp sayılır."""

    def __init__(self, threshold=3):
        self.threshold = threshold
        self.missed = {}

    def observe(self, status, holding_agents):
        lost = []
        holding = set(holding_agents)
        for name in holding:
            if status.get(name) == "offline":
                self.missed[name] = self.missed.get(name, 0) + 1
                if self.missed[name] == self.threshold:
                    lost.append(name)
            else:
                self.missed[name] = 0
        for name in list(self.missed):
            if name not in holding:
                del self.missed[name]
        return lost


def mark_failure_type(conn, task_row, failure_type):
    """Görevin son yönlendirme kaydına hata türünü yazar (sütun yoksa sessiz geçer)."""
    try:
        conn.execute(
            "UPDATE task_routing SET failure_type = ? WHERE id = "
            "(SELECT MAX(id) FROM task_routing WHERE task_id = ?)",
            (failure_type, task_row))
    except sqlite3.OperationalError:
        pass


def fail_offline(conn, holding, lost_agents):
    """Kayıp ajanların görevlerini failed + agent_offline yapar."""
    failed = []
    for h in holding:
        if h["agent_name"] not in lost_agents:
            continue
        error = f"Ajan görev sırasında çevrimdışı oldu ({h['agent_name']})"
        conn.execute("UPDATE tasks SET status = 'failed' WHERE id = ?", (h["task_row"],))
        conn.execute("UPDATE task_routing SET error_message = ? WHERE id = ?",
                     (error, h["routing_id"]))
        mark_failure_type(conn, h["task_row"], AGENT_OFFLINE)
        failed.append({**h, "error": error})
    return failed