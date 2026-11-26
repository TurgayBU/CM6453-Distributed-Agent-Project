"""S4-04: Code Review Agent'ın Master tarafı (veritabanı ve mesaj yardımcıları).

Her kod görevinin (config.REVIEW_CATEGORIES) çıktısı, ona bağlı görevler çalışmadan önce
incelenir. Akışı ControlCenter yürütür; bu modül code_reviews tablosunu ve mesajları hazırlar:

    kod görevi "done" sonucu gelir
        sonuç task_results'a yazılır ama görev 'in_progress' kalır (bağımlılar beklesin)
        review ajanına TASK_ASSIGN(category="review", task_id=<review_id>) gider     -> 'sent'
    review sonucu gelir (TASK_RESULT, task_id=<review_id>)
        ciddi sorun yok                       -> 'approved', görev 'done', sıradakiler gönderilir
        ciddi sorun var, hak var              -> 'changes_requested': görev, görev açıklamasına
                                                 eklenen yorumlarla kodu yazan ajana geri gider;
                                                 düzeltilmiş sonuç gelince tekrar incelenir
        ciddi sorun var, hak bitti            -> 'accepted_with_issues', görev 'done' (yapım durmaz)
        inceleme başarısız / zaman aşımı      -> 'error', görev incelenmeden 'done'
    review ajanı yok                          -> 'skipped', görev 'done'
    düzeltme başarısız olursa                 -> önceki (incelenmiş) sürüm kullanılır

Bir görevin her turu code_reviews'ta ayrı satırdır (round 1, 2, ...).
"""
import json
import sqlite3
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
if str(DB_DIR) not in sys.path:
    sys.path.append(str(DB_DIR))

from migrate_review import ensure_review_table  # noqa: E402

REVIEW_CATEGORY = "review"
REVIEW_WEIGHTS = {"coding": 0.3, "reasoning": 0.5, "context": 0.2}
OPEN = "sent"
FINAL = ("approved", "changes_requested", "accepted_with_issues", "skipped", "error")
LABELS = {"database": "Database", "backend": "Backend", "frontend": "Frontend",
          "testing": "Testing"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def ensure_table(conn) -> None:
    """code_reviews tablosu yoksa oluşturur (eski veritabanları için)."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone():
        ensure_review_table(conn)


def table_exists(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='code_reviews'"
                        ).fetchone() is not None


def is_enabled(config, category: str) -> bool:
    return bool(getattr(config, "CODE_REVIEW_ENABLED", False)) and \
        category in tuple(getattr(config, "REVIEW_CATEGORIES", ()))


# ---------------------------------------------------------------- okuma
_COLUMNS = ("id", "review_id", "task_id", "round", "agent_name", "status", "serious_count",
            "warning_count", "findings", "report", "summary", "model_name", "rework_status",
            "rework_error", "sent_at", "finished_at")


def _row(conn, where: str, params: tuple) -> Optional[dict]:
    row = conn.execute(
        f"""SELECT {", ".join("r." + c for c in _COLUMNS)}, t.task_id, t.category, t.requirement_id
            FROM code_reviews r JOIN tasks t ON t.id = r.task_id
            WHERE {where} ORDER BY r.id DESC LIMIT 1""", params).fetchone()
    if row is None:
        return None
    out = dict(zip(_COLUMNS, row[:len(_COLUMNS)]))
    out["task_row"] = out.pop("task_id")
    out["task_id"], out["category"], out["requirement_id"] = row[len(_COLUMNS):]
    try:
        out["findings"] = json.loads(out["findings"]) if out["findings"] else []
    except ValueError:
        out["findings"] = []
    return out


def get_review(conn, review_id: str) -> Optional[dict]:
    """review_id (TASK_ASSIGN/TASK_RESULT task_id) ile inceleme; yoksa None."""
    try:
        return _row(conn, "r.review_id = ?", (str(review_id),))
    except sqlite3.OperationalError:  # code_reviews tablosu yok
        return None


def latest_review(conn, task_row: int) -> Optional[dict]:
    try:
        return _row(conn, "r.task_id = ?", (task_row,))
    except sqlite3.OperationalError:
        return None


def rounds_sent_back(conn, task_row: int) -> int:
    """Görev kaç kez düzeltmesi için kodu yazan ajana geri gönderildi."""
    return conn.execute("SELECT COUNT(*) FROM code_reviews WHERE task_id = ? AND "
                        "status = 'changes_requested' AND rework_status IS NOT NULL",
                        (task_row,)).fetchone()[0]


def open_review_task_rows(conn) -> set:
    """İncelemesi süren görevler (zaman aşımı / ajan kaybı bu görevlere uygulanmaz:
    kodu yazan ajan işini bitirdi, sonucu inceleme bekliyor)."""
    try:
        return {r[0] for r in conn.execute(
            "SELECT DISTINCT task_id FROM code_reviews WHERE status = ?", (OPEN,))}
    except sqlite3.OperationalError:
        return set()


def rework_in_progress(conn, task_row: int) -> Optional[dict]:
    """Görev, incelemeden sonra düzeltmesi için ajana geri gönderilmiş ve sonucu bekleniyor mu?"""
    review = latest_review(conn, task_row)
    if review and review["status"] == "changes_requested" and review["rework_status"] == "sent":
        return review
    return None


def expired_reviews(conn, timeout_s: float, now: Optional[datetime] = None) -> list:
    now = now or datetime.now()
    out = []
    try:
        rows = conn.execute("SELECT review_id, sent_at FROM code_reviews WHERE status = ?",
                            (OPEN,)).fetchall()
    except sqlite3.OperationalError:
        return []
    for review_id, sent_at in rows:
        try:
            sent = datetime.fromisoformat(sent_at)
        except (TypeError, ValueError):
            continue
        if (now - sent).total_seconds() >= timeout_s:
            out.append(get_review(conn, review_id))
    return [r for r in out if r]


# ---------------------------------------------------------------- yazma
def create_review(conn, task_row: int, agent_name: Optional[str], status: str = OPEN,
                  summary: Optional[str] = None) -> tuple:
    """Yeni inceleme turu. Döndürür: (review_id, round)."""
    round_no = conn.execute("SELECT COUNT(*) FROM code_reviews WHERE task_id = ? AND "
                            "status NOT IN ('skipped', 'error')", (task_row,)).fetchone()[0] + 1
    review_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO code_reviews (review_id, task_id, round, agent_name, status, summary,
                                     sent_at, finished_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (review_id, task_row, round_no, agent_name, status, summary, _now(),
         None if status == OPEN else _now()))
    return review_id, round_no


def finish_review(conn, review_id: str, status: str, details: Optional[dict] = None,
                  report: Optional[str] = None, summary: Optional[str] = None,
                  model_name: Optional[str] = None, agent_name: Optional[str] = None) -> None:
    if status not in FINAL:
        raise ValueError(f"Geçersiz inceleme durumu: {status!r}")
    details = details or {}
    conn.execute(
        """UPDATE code_reviews SET status = ?, serious_count = ?, warning_count = ?, findings = ?,
                  report = COALESCE(?, report), summary = COALESCE(?, summary),
                  model_name = COALESCE(?, model_name), agent_name = COALESCE(?, agent_name),
                  finished_at = ?
           WHERE review_id = ?""",
        (status, details.get("serious"), details.get("warnings"),
         json.dumps(details.get("findings") or [], ensure_ascii=False),
         report, summary, model_name, agent_name, _now(), review_id))


def set_rework(conn, review_id: str, status: str, error: Optional[str] = None) -> None:
    conn.execute("UPDATE code_reviews SET rework_status = ?, rework_error = ? WHERE review_id = ?",
                 (status, error, review_id))


def accept_task(conn, task_row: int) -> None:
    """İncelemesi biten görevi 'done' yapar (bağımlılar dispatch_ready ile gönderilir)."""
    conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (task_row,))


# ---------------------------------------------------------------- mesajlar
def _latest_files(conn, task_row: int) -> dict:
    row = conn.execute("""SELECT output FROM task_results WHERE task_id = ? AND
                          result_status = 'done' ORDER BY id DESC LIMIT 1""",
                       (task_row,)).fetchone()
    try:
        parsed = json.loads(row[0]) if row and row[0] else {}
    except (TypeError, ValueError):
        return {}
    return {str(k): v for k, v in parsed.items() if isinstance(v, str)} if isinstance(parsed, dict) else {}


def review_payload(conn, task_row: int, review_id: str, round_no: int) -> dict:
    """Review ajanına gidecek görev (dispatcher.build_payload biçiminde)."""
    task_id, category, title, requirement = conn.execute(
        """SELECT t.task_id, t.category, t.title, r.requirement_text
           FROM tasks t JOIN requirements r ON r.id = t.requirement_id WHERE t.id = ?""",
        (task_row,)).fetchone()
    files = _latest_files(conn, task_row)
    label = LABELS.get(category, category)
    return {
        "task_id": review_id,
        "task_type": REVIEW_CATEGORY,
        "title": f"Kod incelemesi: {label} (tur {round_no})",
        "description": f"{label} ajanının ürettiği kodu ({', '.join(sorted(files)) or 'dosya yok'}) "
                       "güvenlik açıkları ve eksik hata yönetimi için incele.",
        "requirements": dict(REVIEW_WEIGHTS),
        "context": {"requirement": requirement, "files": files, "reviewed_category": category,
                    "reviewed_task_id": task_id, "review_round": round_no},
    }


def rework_payload(conn, task_row: int, feedback: str, round_no: int) -> tuple:
    """Görevi kodu yazan ajana geri göndermek için son yönlendirmenin payload'ı; açıklamaya
    inceleme yorumları eklenir (rollerin hepsi açıklamayı prompt'a koyar).
    Döndürür: (routing_id, ajan adı, payload)."""
    routing_id, agent_name, payload = conn.execute(
        """SELECT tr.id, a.agent_name, tr.payload FROM task_routing tr
           JOIN agents a ON a.id = tr.agent_id
           WHERE tr.task_id = ? ORDER BY tr.id DESC LIMIT 1""", (task_row,)).fetchone()
    payload = json.loads(payload)
    context = dict(payload.get("context") or {})
    # Ajanın ilk aldığı açıklama korunur; önceki turun yorumları üst üste eklenmez
    original = (context.get("review") or {}).get("original_description") or payload["description"]
    payload["description"] = f"{original}\n\n{feedback}".strip()
    context["review"] = {"round": round_no, "feedback": feedback, "original_description": original}
    context["previous_agent"] = agent_name  # ekip modu: düzeltme kodu yazan bilgisayara gider
    payload["context"] = context
    return routing_id, agent_name, payload


def mark_rework_sent(conn, routing_id: int, payload: dict) -> None:
    """Geri gönderilen görev yeniden ajanda: zaman aşımı yeniden başlar."""
    conn.execute(
        """UPDATE task_routing SET payload = ?, dispatch_status = 'sent', sent_at = ?,
                  error_message = NULL WHERE id = ?""",
        (json.dumps(payload, ensure_ascii=False), _now(), routing_id))


def fallback_feedback(findings: list, round_no: int) -> str:
    """Ajan "feedback" göndermediyse bulgulardan düzeltme talimatı."""
    serious = [f for f in findings if f.get("severity") == "ciddi" and f.get("source") != "model"]
    if not serious:
        return ""
    lines = [f"CODE REVIEW (round {round_no}): fix these serious problems and send the "
             "complete file again."]
    lines += [f"- [{f.get('file')}" + (f" line {f['line']}" if f.get("line") else "") +
              f"] {f.get('message')} Düzeltme: {f.get('fix')}" for f in serious[:8]]
    return "\n".join(lines)


# ---------------------------------------------------------------- panel ve proje
def review_view(conn, task_row: int) -> Optional[dict]:
    """Panelde adımın altında gösterilen inceleme bilgisi."""
    review = latest_review(conn, task_row)
    if review is None:
        return None
    return {
        "review_id": review["review_id"],
        "status": review["status"],
        "round": review["round"],
        "sent_back": rounds_sent_back(conn, task_row),
        "serious": review["serious_count"] or 0,
        "warnings": review["warning_count"] or 0,
        "summary": review["summary"] or "",
        "agent": review["agent_name"],
        "rework_status": review["rework_status"],
        "rework_error": review["rework_error"] or "",
        "report_path": f"review/{review['category']}.md" if review["report"] else None,
    }


def report_for_task(conn, task_row: int) -> Optional[tuple]:
    """(yol, rapor) — görevin son inceleme raporu."""
    try:
        row = conn.execute(
            """SELECT t.category, r.report FROM code_reviews r JOIN tasks t ON t.id = r.task_id
               WHERE r.task_id = ? AND r.report IS NOT NULL ORDER BY r.id DESC LIMIT 1""",
            (task_row,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return (f"review/{row[0]}.md", row[1]) if row else None


def review_reports(conn, requirement_id: int) -> dict:
    """Gereksinimin görevlerinin son inceleme raporları: {"review/backend.md": "..."}."""
    out = {}
    try:
        rows = conn.execute("SELECT id FROM tasks WHERE requirement_id = ? ORDER BY id",
                            (requirement_id,)).fetchall()
    except sqlite3.OperationalError:
        return out
    for (task_row,) in rows:
        found = report_for_task(conn, task_row)
        if found:
            out[found[0]] = found[1]
    return out
