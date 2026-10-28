"""S2-05: HttpAgentClient ile gerçek ajana görev gönderme testleri."""
import pytest

from agent_helpers import running_agent
from agent_client import DispatchError, HttpAgentClient

PAYLOAD = {
    "task_id": "t-1",
    "task_type": "frontend",
    "title": "Form",
    "description": "Form: giriş formu",
    "requirements": {"coding": 0.7, "reasoning": 0.2, "context": 0.1},
}


def test_gorev_ajana_ulasir_ve_kabul_edilir():
    with running_agent("agent_melisa", "frontend") as (agent, url):
        client = HttpAgentClient({"agent_melisa": url}, timeout=3)
        assert client("agent_melisa", PAYLOAD) is True
        kuyruk = agent.list_tasks()
    assert kuyruk[0]["task_id"] == "t-1"
    assert kuyruk[0]["weights"] == PAYLOAD["requirements"]
    assert kuyruk[0]["title"] == "Form"


def test_ajan_reddederse_dispatch_error():
    with running_agent("agent_merve", "backend") as (_, url):
        client = HttpAgentClient({"agent_merve": url}, timeout=3)
        with pytest.raises(DispatchError, match="reddetti"):
            client.send("agent_merve", PAYLOAD)  # frontend görevi backend ajana


def test_adres_tanimsiz_ajan():
    with pytest.raises(DispatchError, match="adres tanımlı değil"):
        HttpAgentClient({}).send("agent_yok", PAYLOAD)


def test_kapali_ajan_ulasilamadi():
    client = HttpAgentClient({"agent_melisa": "http://127.0.0.1:9"}, timeout=1)
    with pytest.raises(DispatchError, match="ulaşılamadı"):
        client.send("agent_melisa", PAYLOAD)


def test_protokol_disi_yanit():
    class Yanit:
        status_code = 200

        def json(self):
            return {"ok": True}

    client = HttpAgentClient({"a": "http://x"}, post=lambda *a, **k: Yanit())
    with pytest.raises(DispatchError, match="geçersiz yanıt"):
        client.send("a", PAYLOAD)
