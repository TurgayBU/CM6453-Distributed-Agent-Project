import json

from master_agent import MasterAgent

GECERLI = json.dumps({"tasks": [
    {"category": "frontend", "title": "Arayüz", "description": "x", "priority": 1},
    {"category": "backend", "title": "API", "description": "x", "priority": 2},
    {"category": "database", "title": "Şema", "description": "x", "priority": 3},
    {"category": "testing", "title": "Testler", "description": "x", "priority": 4},
]})


class SahteLLM:
    def generate(self, prompt):
        return GECERLI


class SahteDB:
    def save_requirement(self, text):
        return "1"


def test_break_down_ve_dispatch_baglandi():
    agent = MasterAgent(SahteLLM(), SahteDB(), {})
    agent.receive_requirement("Online kütüphane sistemi geliştir")
    tasks = agent.break_down("Online kütüphane sistemi geliştir")
    assert len(tasks) == 4
    routes = agent.dispatch(tasks)
    assert len(routes) == 4
    assert all(r["send_status"] == "sent" for r in routes)
    assert agent.state == "done"