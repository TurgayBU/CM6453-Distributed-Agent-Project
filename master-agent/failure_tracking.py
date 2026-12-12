"""S4-05: görev sırasında ajan kaybını algılama, hata türünü DB'ye yazma ve
geçici hatada görevi aynı ajana yeniden göndermeyi planlama.

Her deneme task_routing'de ayrı satırdır; ilk rota ezilmez:
    eski deneme : dispatch_status='failed', failure_type
    yeni deneme : dispatch_status='pending', retry_at=<zamanı gelince gönderilir>
"""
import json
import sqlite3
from datetime import datetime, timedelta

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


def _has_column(conn, table, column):
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def retries_used(conn, task_row, agent_id=None):
    """Bu görev için kaç kez yeniden deneme planlandı (ilk gönderim sayılmaz).
    agent_id verilirse yalnızca o ajandaki denemeler sayılır (S4-06: aktarma
    satırları yeni ajanın deneme hakkını tüketmez)."""
    if agent_id is None:
        n = conn.execute("SELECT COUNT(*) FROM task_routing WHERE task_id = ?", (task_row,)).fetchone()[0]
    else:
        n = conn.execute(
            "SELECT COUNT(*) FROM task_routing WHERE task_id = ? AND agent_id = ?",
            (task_row, agent_id),
        ).fetchone()[0]
    return max(0, n - 1)


def tried_agents(conn, task_row):
    """Bu görevin daha önce yönlendirildiği ajan adları (kronolojik sırada, tekrarsız)."""
    rows = conn.execute(
        """SELECT a.agent_name
           FROM task_routing tr
           JOIN agents a ON a.id = tr.agent_id
           WHERE tr.task_id = ?
           GROUP BY a.agent_name
           ORDER BY MIN(tr.id)""",
        (task_row,),
    ).fetchall()
    return [r[0] for r in rows]


def reassignments_used(conn, task_row):
    """Bu görev kaç kez başka bir ajana aktarıldı."""
    if _has_column(conn, "task_routing", "attempt_kind"):
        return conn.execute(
            "SELECT COUNT(*) FROM task_routing WHERE task_id = ? AND attempt_kind = 'reassign'",
            (task_row,),
        ).fetchone()[0]
    n = conn.execute(
        "SELECT COUNT(DISTINCT agent_id) FROM task_routing WHERE task_id = ?",
        (task_row,),
    ).fetchone()[0]
    return max(0, n - 1)


def schedule_retry(conn, task_row, failure_type, delay, now=None):
    """Son denemeyi 'failed' yapar, aynı ajana bekleyen yeni bir deneme ekler.
    Görev 'in_progress' kalır; bağımlı görevler beklemeye devam eder."""
    now = now or datetime.now()
    last = conn.execute(
        "SELECT id, agent_id, payload FROM task_routing WHERE task_id = ? ORDER BY id DESC LIMIT 1",
        (task_row,)).fetchone()
    if last is None:
        return None
    routing_id, agent_id, payload = last
    conn.execute("UPDATE task_routing SET dispatch_status = 'failed', retry_at = NULL WHERE id = ?",
                 (routing_id,))
    mark_failure_type(conn, task_row, failure_type)
    retry_at = (now + timedelta(seconds=delay)).isoformat(timespec="seconds")
    if _has_column(conn, "task_routing", "attempt_kind"):
        cur = conn.execute(
            "INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, retry_at, attempt_kind) "
            "VALUES (?, ?, ?, 'pending', ?, 'retry')",
            (task_row, agent_id, payload, retry_at),
        )
    else:
        cur = conn.execute(
            "INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, retry_at) "
            "VALUES (?, ?, ?, 'pending', ?)", (task_row, agent_id, payload, retry_at))
    conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (task_row,))
    return {"routing_id": cur.lastrowid, "retry_at": retry_at}


def schedule_reassign(conn, task_row, new_agent_name, failure_type, context_patch=None, now=None):
    """Son denemeyi 'failed' yapar, en uygun yeni ajana bekleyen yeni bir yönlendirme ekler.
    Görev 'in_progress' kalır; bağımlılar yeni ajan bitirene kadar bekler."""
    now = now or datetime.now()
    last = conn.execute(
        "SELECT id, agent_id, payload FROM task_routing WHERE task_id = ? ORDER BY id DESC LIMIT 1",
        (task_row,)).fetchone()
    if last is None:
        return None
    new_row = conn.execute("SELECT id FROM agents WHERE agent_name = ?", (new_agent_name,)).fetchone()
    if new_row is None:
        return None
    routing_id, old_agent_id, raw_payload = last
    new_agent_id = new_row[0]

    payload = json.loads(raw_payload)
    if context_patch:
        ctx = dict(payload.get("context") or {})
        ctx.update(context_patch)
        payload["context"] = ctx
    updated_payload = json.dumps(payload, ensure_ascii=False)

    conn.execute("UPDATE task_routing SET dispatch_status = 'failed', retry_at = NULL WHERE id = ?",
                 (routing_id,))
    mark_failure_type(conn, task_row, failure_type)
    retry_at = now.isoformat(timespec="seconds")
    if _has_column(conn, "task_routing", "reassigned_from_agent_id") and _has_column(conn, "task_routing", "attempt_kind"):
        cur = conn.execute(
            """INSERT INTO task_routing
               (task_id, agent_id, payload, dispatch_status, retry_at, reassigned_from_agent_id, attempt_kind)
               VALUES (?, ?, ?, 'pending', ?, ?, 'reassign')""",
            (task_row, new_agent_id, updated_payload, retry_at, old_agent_id),
        )
    else:
        cur = conn.execute(
            "INSERT INTO task_routing (task_id, agent_id, payload, dispatch_status, retry_at) "
            "VALUES (?, ?, ?, 'pending', ?)",
            (task_row, new_agent_id, updated_payload, retry_at),
        )
    conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (task_row,))
    return {
        "routing_id": cur.lastrowid,
        "retry_at": retry_at,
        "from_agent_id": old_agent_id,
        "to_agent_id": new_agent_id,
        "to_agent": new_agent_name,
    }


def due_retries(conn, now=None):
    """Zamanı gelmiş yeniden deneme ve aktarmalar (en eskisi önce)."""
    now = (now or datetime.now()).isoformat(timespec="seconds")
    has_kind = _has_column(conn, "task_routing", "attempt_kind")
    kind_col = "COALESCE(tr.attempt_kind, 'retry')" if has_kind else "'retry'"
    rows = conn.execute(
        f"""SELECT tr.id, t.id, t.task_id, t.category, t.requirement_id,
                   a.agent_name, tr.payload, {kind_col}, tr.agent_id
            FROM task_routing tr
            JOIN tasks t ON t.id = tr.task_id
            JOIN agents a ON a.id = tr.agent_id
            WHERE tr.dispatch_status = 'pending' AND tr.retry_at IS NOT NULL
              AND tr.retry_at <= ? AND t.status = 'in_progress'
            ORDER BY tr.retry_at, tr.id""", (now,)).fetchall()
    return [{"routing_id": r[0], "task_row": r[1], "task_id": r[2], "category": r[3],
             "requirement_id": r[4], "agent_name": r[5], "payload": json.loads(r[6]),
             "attempt_kind": r[7], "agent_id": r[8]}
            for r in rows]


def mark_retry_sent(conn, routing_id, now=None):
    sent_at = (now or datetime.now()).isoformat(timespec="seconds")
    conn.execute("UPDATE task_routing SET dispatch_status = 'sent', sent_at = ?, retry_at = NULL "
                 "WHERE id = ?", (sent_at, routing_id))
