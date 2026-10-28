import sys
import uuid
from pathlib import Path

# shared/ klasörünü import edebilmek için repo kökünü yola ekle
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.models import Task  # noqa: E402
from agent_selector import select_agent  # noqa: E402


def mock_send(target_agent, payload):
    """Worker ajanlar henüz yok: sahte gönderim, her zaman başarılı."""
    return True


def build_payload(task):
    return {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "description": task.description,
        "requirements": task.requirements,
    }


def dispatch(tasks, send=mock_send, agents=None, config=None):
    """break_down() çıktısını alır, her alt görevi yetenek puanına göre
    hedef ajana eşler, payload hazırlar, gönderir. Her görev için bir
    yönlendirme kaydı döndürür."""
    routes = []
    for t in tasks:
        category = t["category"]
        task_type = t.get("task_type") or t.get("dominant_skill") or "coding"
        task = Task(
            task_id=str(uuid.uuid4()),
            task_type=category,
            description=f'{t.get("title", "")}: {t.get("description", "")}',
            requirements={},
        )
        selection = select_agent(
            category=category,
            task_type=task_type,
            agents=agents,
            config=config,
        )

        error = None
        if selection.agent_id is None:
            task.assigned_agent = None
            task.status = "failed"
            error = selection.reason
            payload = build_payload(task)
        else:
            task.assigned_agent = selection.agent_id
            payload = build_payload(task)
            try:
                ok = send(task.assigned_agent, payload)
                task.status = "in_progress" if ok else "failed"
                if not ok:
                    error = "Gönderim başarısız oldu"
            except Exception as e:  # gönderim hatası programı çökertmesin
                task.status = "failed"
                error = str(e)

        routes.append({
            "task": task,
            "target_agent": task.assigned_agent,
            "payload": payload,
            "send_status": "sent" if task.status == "in_progress" else "failed",
            "error": error,
            "selection": selection,
        })
    return routes