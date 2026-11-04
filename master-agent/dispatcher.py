import sys
import uuid
from pathlib import Path

# shared/ klasörünü import edebilmek için repo kökünü yola ekle
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.models import Task  # noqa: E402
from agent_selector import select_agent  # noqa: E402
from task_dependencies import missing_dependencies  # noqa: E402


def mock_send(target_agent, payload):
    """Gerçek ajan bağlantısı olmadan test/demo için sahte gönderim, her zaman başarılı.
    Gerçek gönderim için agent_client.HttpAgentClient kullanılır (S2-05)."""
    return True


def build_payload(task, title="", context=None):
    return {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "title": title,
        "description": task.description,
        # S2-03: görevin yetenek ağırlıkları (coding / reasoning / context)
        "requirements": task.requirements,
        # S3-07: görevin ihtiyaç duyduğu bağlam (gereksinim + önceki çıktılar)
        "context": dict(context or {}),
    }


def dependencies_enforced(config=None):
    """S3-07: bağımlılık sırası uygulanacak mı? (config.ENFORCE_TASK_DEPENDENCIES)"""
    if config is None:
        return True
    if isinstance(config, dict):
        return bool(config.get("ENFORCE_TASK_DEPENDENCIES", True))
    return bool(getattr(config, "ENFORCE_TASK_DEPENDENCIES", True))


def dispatch(tasks, send=mock_send, agents=None, config=None, completed=None,
             context=None):
    """break_down() çıktısını alır, her alt görevi yetenek puanına göre
    hedef ajana eşler, payload hazırlar, gönderir. Her görev için bir
    yönlendirme kaydı döndürür.

    send   : send(target_agent, payload) -> bool. Hata durumunda istisna
             fırlatabilir; istisna mesajı rotanın `error` alanına yazılır.
    agents : aday ajan listesi (S2-05'te DB'den agent_registry ile gelir).
             None ise agent_selector.AGENT_PROFILES kullanılır.
    completed : S3-07, tamamlanmış kategoriler (ör. {"database"}). Görevin
             `depends_on` listesindeki işlerin hepsi bitmemişse görev
             gönderilmez; ajanı seçilir ama rota "pending" olarak bekler
             (`waiting_for` alanında eksik bağımlılıklar yazar).
             Bekleyen görevler db_writer.save_result() ile bağımlılık
             tamamlanınca distribution.dispatch_ready() ile gönderilir.

    context : S3-07, her görevin payload'ına eklenecek ortak bağlam
             (ör. {"requirement": "gereksinim metni"}).

    Rotalar `tasks` ile aynı sırada döner (save_run ve kontrol paneli zip'liyor).
    """
    completed = set(completed or ())
    enforce = dependencies_enforced(config)
    routes = []
    for t in tasks:
        category = t["category"]
        weights = t.get("weights") or t.get("capabilities") or t.get("capability_weights")
        task_type = t.get("task_type") or t.get("dominant_skill") or "coding"
        task = Task(
            task_id=str(uuid.uuid4()),
            task_type=category,
            description=f'{t.get("title", "")}: {t.get("description", "")}',
            requirements=dict(weights) if isinstance(weights, dict) else {},
        )
        selection = select_agent(
            category=category,
            task_type=task_type,
            agents=agents,
            config=config,
            weights=weights,
        )

        error = None
        waiting_for = missing_dependencies(t, completed) if enforce else []
        if selection.agent_id is None:
            task.assigned_agent = None
            task.status = "failed"
            error = selection.reason
            payload = build_payload(task, t.get("title", ""), context)
        else:
            task.assigned_agent = selection.agent_id
            payload = build_payload(task, t.get("title", ""), context)
            if waiting_for:
                # S3-07: bağımlılık bitmeden gönderme, sırasını beklesin
                task.status = "pending"
                routes.append({
                    "task": task,
                    "target_agent": task.assigned_agent,
                    "payload": payload,
                    "send_status": "pending",
                    "error": None,
                    "selection": selection,
                    "waiting_for": waiting_for,
                })
                continue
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
            "waiting_for": [],
        })
    return routes
