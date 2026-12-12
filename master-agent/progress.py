"""
Gereksinimin yapım ilerlemesi (panel için).

Panel bir gereksinim gönderdiğinde görevler database -> backend -> frontend /
testing -> integration sırasıyla ajanlara gider (S3-07, S4-02) ve sonuçları TASK_RESULT ile döner (S3-05).
Bu modül veritabanından o gereksinimin anlık durumunu toplar:

    requirement_progress(conn, requirement_id=None) -> dict   (None: en son gereksinim)
    task_output(conn, task_id)                       -> dict   (görevin ürettiği dosyalar)

S4-04: her adımda "review" alanı kod incelemesinin durumunu, "files" listesi de inceleme
raporunu (review/<kategori>.md) içerir.

Süreler sunucuda saniye olarak hesaplanır; task_routing.sent_at yerel saatle,
TASK_RESULT.finished_at UTC ile, requirements.created_at SQLite UTC'siyle yazıldığı
için tarayıcıya ham zaman göndermek saat dilimi hatalarına yol açıyordu.
"""
import json
from datetime import datetime, timezone
from typing import Optional

import code_review

PIPELINE = ("database", "backend", "frontend", "testing", "integration")
LABELS = {"database": "Database", "backend": "Backend",
          "frontend": "Frontend", "testing": "Testing", "integration": "Integration"}


def _parse(ts, assume_utc: bool = False) -> Optional[datetime]:
    """Zamanı saat dilimi bilgili datetime'a çevirir. Bilgisiz zamanlar yerel saat
    (assume_utc=True ise UTC) kabul edilir."""
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc) if assume_utc else dt.astimezone()
    return dt


def _seconds(start: Optional[datetime], end: Optional[datetime]) -> Optional[float]:
    if start is None or end is None:
        return None
    return max(0.0, round((end - start).total_seconds(), 1))


def _files(output) -> dict:
    """task_results.output: JSON {"yol": "içerik"} ise sözlük, değilse boş."""
    try:
        parsed = json.loads(output) if output else None
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): v for k, v in parsed.items() if isinstance(v, str)}


def _details(raw) -> dict:
    """task_results.details: TASK_RESULT.details JSON'u (S4-03, ör. test sayıları)."""
    try:
        parsed = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (name,)).fetchone() is not None


def _table_columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _routing_history(conn, row_id: int, routing_cols: set[str]):
    ft_col = "tr.failure_type" if "failure_type" in routing_cols else "NULL"
    kind_col = "COALESCE(tr.attempt_kind, 'initial')" if "attempt_kind" in routing_cols else "'initial'"
    from_join = (
        "LEFT JOIN agents fa ON fa.id = tr.reassigned_from_agent_id"
        if "reassigned_from_agent_id" in routing_cols
        else "LEFT JOIN agents fa ON 0 = 1"
    )
    from_col = "fa.agent_name" if "reassigned_from_agent_id" in routing_cols else "NULL"
    rows = conn.execute(
        f"""SELECT a.agent_name, tr.dispatch_status, {ft_col}, {kind_col},
                   tr.error_message, {from_col}
            FROM task_routing tr
            JOIN agents a ON a.id = tr.agent_id
            {from_join}
            WHERE tr.task_id = ?
            ORDER BY tr.id""",
        (row_id,),
    ).fetchall()
    history = [
        {
            "agent": r[0],
            "status": r[1],
            "failure_type": r[2],
            "kind": r[3] or "initial",
            "error": r[4] or "",
        }
        for r in rows
    ]
    reassigned_from = None
    reassigned_to = None
    for idx, r in enumerate(rows):
        if (r[3] == "reassign") or (idx > 0 and r[0] != rows[idx - 1][0]):
            reassigned_from = r[5] or (rows[idx - 1][0] if idx > 0 else None)
            reassigned_to = r[0]
    return history, reassigned_from, reassigned_to


def _plan_card(conn, req_id: int) -> Optional[dict]:
    """Panelin Plan kartı: planı kim yaptı (RAIF DGX / yerel model / dosya), tablolar, parçalar.
    Plan yoksa (tek seferde yapım) None."""
    if not _table_exists(conn, "build_plans"):
        return None
    row = conn.execute("SELECT plan FROM build_plans WHERE requirement_id = ?", (req_id,)).fetchone()
    if not row:
        return None
    try:
        plan = json.loads(row[0])
    except (ValueError, TypeError):
        return None
    if not plan.get("planner"):
        return None   # bu bilgi eklenmeden önceki plan: kimin yaptığı bilinmiyor, kart gösterilmez
    contract = plan.get("contract") or {}
    tables = [e.get("name") for e in contract.get("entities") or []] or list(plan.get("resources") or {})
    return {**plan["planner"],
            "tables": [t for t in tables if t],
            "parts": [p.get("name") for p in plan.get("parts") or []],
            "endpoints": len(contract.get("endpoints") or [])}


def requirement_progress(conn, requirement_id: Optional[int] = None,
                         now: Optional[datetime] = None) -> Optional[dict]:
    """Gereksinimin adım adım durumu. Gereksinim yoksa None."""
    now = now or datetime.now(timezone.utc)
    if requirement_id is None:
        row = conn.execute("SELECT id, requirement_text, created_at FROM requirements "
                           "ORDER BY id DESC LIMIT 1").fetchone()
    else:
        row = conn.execute("SELECT id, requirement_text, created_at FROM requirements "
                           "WHERE id = ?", (requirement_id,)).fetchone()
    if row is None:
        return None
    req_id, text, created_at = row
    created = _parse(created_at, assume_utc=True)

    has_results = _table_exists(conn, "task_results")
    has_deps = _table_exists(conn, "task_dependencies")
    routing_cols = _table_columns(conn, "task_routing")
    # S4-03: eski veritabanında details sütunu olmayabilir
    details_col = "details" if has_results and "details" in {
        r[1] for r in conn.execute("PRAGMA table_info(task_results)")} else "NULL"
    has_reviews = _table_exists(conn, "code_reviews")

    tasks = conn.execute(
        """SELECT t.id, t.task_id, t.category, t.title, t.description, t.status,
                  a.agent_name, a.model_name, tr.dispatch_status, tr.sent_at, tr.error_message
           FROM tasks t
           LEFT JOIN task_routing tr ON tr.id = (
               SELECT MAX(id) FROM task_routing WHERE task_id = t.id)
           LEFT JOIN agents a ON a.id = tr.agent_id
           WHERE t.requirement_id = ?
           ORDER BY t.id""",
        (req_id,),
    ).fetchall()

    status_by_row = {t[0]: t[5] for t in tasks}
    category_by_row = {t[0]: t[2] for t in tasks}

    steps = []
    last_finish = None
    for (row_id, task_id, category, title, description, status, agent, model,
         dispatch, sent_at, routing_error) in tasks:
        result = None
        if has_results:
            result = conn.execute(
                f"""SELECT result_status, output, error_message, attempts, summary,
                          model_name, finished_at, duration_seconds, {details_col}
                   FROM task_results WHERE task_id = ? ORDER BY id DESC LIMIT 1""",
                (row_id,),
            ).fetchone()
        depends_on = []
        if has_deps:
            depends_on = [category_by_row.get(r[0]) for r in conn.execute(
                "SELECT depends_on_task_id FROM task_dependencies WHERE task_id = ? "
                "ORDER BY depends_on_task_id", (row_id,))]
            depends_on = [c for c in depends_on if c]
        waiting_for = [c for c in depends_on
                       if status == "pending" and
                       any(status_by_row[r] != "done" for r in status_by_row
                           if category_by_row[r] == c)]

        started = _parse(sent_at) if dispatch == "sent" else None
        history, reassigned_from, reassigned_to = _routing_history(conn, row_id, routing_cols)
        step = {
            "task_id": task_id,
            "category": category,
            "label": LABELS.get(category, category),
            "title": title,
            "description": description,
            "status": status,
            "agent": agent if dispatch in ("sent", "pending") else None,
            "model": model,
            "reassigned_from": reassigned_from,
            "reassigned_to": reassigned_to,
            "history": history,
            "depends_on": depends_on,
            "waiting_for": waiting_for,
            "elapsed_seconds": None,
            "attempts": None,
            "summary": "",
            "error": routing_error or "",
            "files": [],
            "details": {},
        }
        if result is not None:
            (r_status, output, r_error, attempts, summary, r_model,
             finished_at, duration, details) = result
            finished = _parse(finished_at)
            if finished and (last_finish is None or finished > last_finish):
                last_finish = finished
            files = _files(output)
            step.update({
                "elapsed_seconds": duration if duration is not None else _seconds(started, finished),
                "attempts": attempts,
                "summary": summary or "",
                "error": r_error or step["error"],
                "model": r_model or model,
                "files": [{"path": p, "lines": c.count("\n") + (0 if c.endswith("\n") or not c else 1),
                           "bytes": len(c.encode("utf-8"))} for p, c in sorted(files.items())],
                "details": _details(details),
            })
        elif status == "in_progress":
            step["elapsed_seconds"] = _seconds(started, now)
        # S4-04: kod incelemesi (durum, tur, ciddi sorun sayısı) ve raporu
        step["review"] = code_review.review_view(conn, row_id) if has_reviews else None
        report = code_review.report_for_task(conn, row_id) if has_reviews else None
        if report:
            # report_text: "text" adı gereksinim metnini (yukarıda) ezip panelin başlığında
            # inceleme raporunu gösteriyordu
            path, report_text = report
            step["files"] = [f for f in step["files"] if f["path"] != path] + [{
                "path": path,
                "lines": report_text.count("\n") + (0 if report_text.endswith("\n") or not report_text else 1),
                "bytes": len(report_text.encode("utf-8"))}]
        steps.append(step)

    order = {c: i for i, c in enumerate(PIPELINE)}
    steps.sort(key=lambda s: order.get(s["category"], len(order)))

    counts = {s: sum(1 for st in steps if st["status"] == s)
              for s in ("pending", "in_progress", "done", "failed")}
    total = len(steps)
    finished = total > 0 and counts["pending"] + counts["in_progress"] == 0
    if not finished:
        state = "running"
    elif counts["failed"] == 0 and not any("(eksik:" in str(st.get("summary") or "") for st in steps):
        state = "done"
    elif counts["done"] == 0:
        state = "failed"
    else:
        # bir adım başarısız ya da bir parçası eklenemedi (tam deneme 20261202-125901: randevu
        # oluşturma eklenemediği halde sonuç "done" görünüyordu)
        state = "partial"
    end = (last_finish or now) if finished else now

    from conflict_resolution import conflict_records
    return {
        "plan": _plan_card(conn, req_id),
        "conflicts": conflict_records(conn, req_id),
        "requirement": {"id": req_id, "text": text},
        "state": state,
        "finished": finished,
        "total": total,
        "done": counts["done"],
        "failed": counts["failed"],
        "running": counts["in_progress"],
        "waiting": counts["pending"],
        "percent": round(100 * (counts["done"] + counts["failed"]) / total) if total else 0,
        "elapsed_seconds": _seconds(created, end),
        "current": [{"category": s["category"], "agent": s["agent"]}
                    for s in steps if s["status"] == "in_progress"],
        "steps": steps,
    }


def task_output(conn, task_id: str) -> Optional[dict]:
    """Görevin son sonucunun dosyaları ve özeti. Görev yoksa None."""
    row = conn.execute("SELECT id, category, title, requirement_id FROM tasks WHERE task_id = ?",
                       (str(task_id),)).fetchone()
    if row is None:
        return None
    row_id, category, title, requirement_id = row
    result = None
    if _table_exists(conn, "task_results"):
        result = conn.execute(
            """SELECT result_status, output, summary, error_message, attempts, model_name
               FROM task_results WHERE task_id = ? ORDER BY id DESC LIMIT 1""",
            (row_id,),
        ).fetchone()
    if result is None:
        return {"task_id": task_id, "category": category, "title": title,
                "status": None, "files": {}, "summary": "", "error": "", "text": ""}
    status, output, summary, error, attempts, model = result
    files = _files(output)
    if category == 'integration' and 'integration/report.md' in files:
        from conflict_resolution import conflict_records, report_section
        files['integration/report.md'] += report_section(conflict_records(conn, requirement_id))

    report = code_review.report_for_task(conn, row_id)
    if report:
        files = {**files, report[0]: report[1]}
    return {"task_id": task_id, "category": category, "title": title, "status": status,
            "files": files, "summary": summary or "", "error": error or "",
            "attempts": attempts, "model": model,
            # dosya sözlüğü değilse (düz metin çıktı) olduğu gibi gösterilir
            "text": "" if files else (output or "")}
