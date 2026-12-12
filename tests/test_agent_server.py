"""S2-08: Worker ajan sunucusu (/heartbeat, /task) testleri. Gerçek HTTP kullanır."""
import requests

from agent_helpers import running_agent, WorkerAgent
from agent_server import HeartbeatSender
from shared import protocol


def gorev(task_id="t1", category="frontend"):
    return protocol.make_task_assign(task_id, category, "Form", "Giriş formu")


def test_heartbeat_online_doner():
    with running_agent("agent_melisa", "frontend", model_name="qwen2.5-coder:7b") as (_, url):
        r = requests.get(f"{url}/heartbeat", timeout=3)
    assert r.status_code == 200
    hb = protocol.validate_message(r.json(), expected_type=protocol.HEARTBEAT)
    assert hb["agent_name"] == "agent_melisa"
    assert hb["status"] == "online"
    assert hb["model_name"] == "qwen2.5-coder:7b"


def test_gorev_kabul_edilir_ve_ajan_busy_olur():
    with running_agent("agent_melisa", "frontend") as (agent, url):
        r = requests.post(f"{url}/task", json=gorev(), timeout=3)
        hb = requests.get(f"{url}/heartbeat", timeout=3).json()
        kuyruk = requests.get(f"{url}/tasks", timeout=3).json()["tasks"]
    assert r.status_code == 202
    assert r.json()["type"] == protocol.TASK_ACK and r.json()["accepted"] is True
    assert hb["status"] == "busy" and hb["current_task"] == "t1"
    assert [t["task_id"] for t in kuyruk] == ["t1"]


def test_yanlis_kategori_reddedilir():
    with running_agent("agent_melisa", "frontend") as (_, url):
        r = requests.post(f"{url}/task", json=gorev(category="backend"), timeout=3)
    assert r.status_code == 409
    assert r.json()["accepted"] is False
    assert "Kategori" in r.json()["reason"]


def test_kuyruk_dolunca_reddedilir_ve_clear_bosaltir():
    with running_agent("agent_merve", "backend", max_queue=1) as (agent, url):
        assert requests.post(f"{url}/task", json=gorev("t1", "backend"), timeout=3).status_code == 202
        r = requests.post(f"{url}/task", json=gorev("t2", "backend"), timeout=3)
        assert r.status_code == 409 and "dolu" in r.json()["reason"]
        assert requests.post(f"{url}/tasks/clear", timeout=3).json() == {"cleared": 1}
        assert agent.status == "online"


def test_protokole_uymayan_istek_400():
    with running_agent("agent_okan", "testing") as (_, url):
        r1 = requests.post(f"{url}/task", data="json değil", timeout=3)
        r2 = requests.post(f"{url}/task", json={"type": "TASK_ASSIGN"}, timeout=3)
    assert r1.status_code == 400
    assert r2.status_code == 400


def test_ayni_gorev_iki_kez_kuyruga_eklenmez():
    agent = WorkerAgent("agent_esra", "database")
    agent.receive_task(gorev("t1", "database"))
    ack = agent.receive_task(gorev("t1", "database"))
    assert ack["accepted"] is True
    assert len(agent.list_tasks()) == 1


def test_heartbeat_sender_master_api_ye_durum_yollar():
    gonderilen = []

    class Yanit:
        status_code = 200

    def sahte_post(url, json, timeout):
        gonderilen.append((url, json))
        return Yanit()

    agent = WorkerAgent("agent_okan", "testing")
    sender = HeartbeatSender(agent, "http://master:8000/", post=sahte_post)
    assert sender.send_once() is True
    assert gonderilen == [("http://master:8000/api/agents/status",
                           {"agent_name": "agent_okan", "status": "online"})]


def test_heartbeat_sender_master_kapaliyken_cokmez():
    def bozuk_post(*a, **k):
        raise requests.ConnectionError("kapalı")

    sender = HeartbeatSender(WorkerAgent("a", "testing"), "http://master:8000", post=bozuk_post)
    assert sender.send_once() is False


def test_aktarilan_farkli_kategorideki_gorev_kabul_edilir():
    with running_agent("agent_okan", "testing") as (_, url):
        msg = protocol.make_task_assign(
            "t-reassign", "backend", "API", "Backend API",
            context={"reassigned_from": "agent_merve"},
        )
        r = requests.post(f"{url}/task", json=msg, timeout=3)
    assert r.status_code == 202
    assert r.json()["accepted"] is True


def test_task_runner_gorev_kategorisine_gore_rol_yukler():
    from types import SimpleNamespace
    from task_runner import TaskRunner

    loaded = []

    def loader(category):
        loaded.append(category)
        return SimpleNamespace(run=lambda t, ctx, llm: {
            "status": "done", "files": {f"{category}/app.py": "ok"},
        })

    agent = WorkerAgent("agent_okan", "testing", model_name="qwen2.5-coder:7b")
    runner = TaskRunner(agent, role_loader=loader, llm_factory=lambda m: None)
    msg = protocol.make_task_assign(
        "t-cross", "backend", "API", "Backend API",
        context={"reassigned_from": "agent_merve", "llm": "ollama"},
    )
    res = runner.execute(msg)
    assert loaded == ["backend"]
    assert res["status"] == "done"
    assert res["files"] == {"backend/app.py": "ok"}
