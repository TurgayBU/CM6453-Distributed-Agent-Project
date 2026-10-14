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


def dispatch(tasks, send=mock_send):
    """break_down() çıktısını alır, her alt görevi yetenek puanına göre
    hedef ajana eşler, payload hazırlar, gönderir. Her görev için bir
    yönlendirme kaydı döndürür."""
    routes = []
    for t in tasks:
        category = t["category"]
        task = Task(
            task_id=str(uuid.uuid4()),
            task_type=category,
            description=f'{t.get("title", "")}: {t.get("description", "")}',
            requirements={},
        )
        task.assigned_agent = select_agent(category)["name"]
        payload = build_payload(task)

        error = None
        try:
            ok = send(task.assigned_agent, payload)
            task.status = "in_progress" if ok else "failed"
        except Exception as e:  # gönderim hatası programı çökertmesin
            task.status = "failed"
            error = str(e)

        routes.append({
            "task": task,
            "target_agent": task.assigned_agent,
            "payload": payload,
            "send_status": "sent" if task.status == "in_progress" else "failed",
            "error": error,
        })
    return routes