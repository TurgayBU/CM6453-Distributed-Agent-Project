import json

from master_agent import MasterAgent

GECERLI = json.dumps({"tasks": [
    {"category": "frontend", "title": "Arayüz", "description": "x", "priority": 1,
     "weights": {"coding": 0.7, "reasoning": 0.2, "context": 0.1}},
    {"category": "backend", "title": "API", "description": "x", "priority": 2,
     "weights": {"coding": 0.4, "reasoning": 0.5, "context": 0.1}},
    {"category": "database", "title": "Şema", "description": "x", "priority": 3,
     "weights": {"coding": 0.2, "reasoning": 0.6, "context": 0.2}},
    {"category": "testing", "title": "Testler", "description": "x", "priority": 4,
     "weights": {"coding": 0.3, "reasoning": 0.5, "context": 0.2}},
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
    assert len(tasks) == 5  # S4-02: LLM'in 4 görevi + integration
    routes = agent.dispatch(tasks)
    assert len(routes) == 5
    # S3-07: önce sadece database gönderilir, diğerleri bağımlılığını bekler
    durum = {r["task"].task_type: r["send_status"] for r in routes}
    assert durum == {"database": "sent", "backend": "pending",
                     "frontend": "pending", "testing": "pending", "integration": "pending"}
    assert agent.state == "done"