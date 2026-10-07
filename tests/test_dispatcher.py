from dispatcher import dispatch

GOREVLER = [
    {"category": "frontend", "title": "Arayüz", "description": "x"},
    {"category": "backend", "title": "API", "description": "x"},
    {"category": "database", "title": "Şema", "description": "x"},
    {"category": "testing", "title": "Testler", "description": "x"},
]


def test_her_gorev_ajana_eslenir():
    routes = dispatch(GOREVLER)
    assert len(routes) == 4
    assert [r["target_agent"] for r in routes] == [
        "frontend-agent", "backend-agent", "database-agent", "testing-agent"
    ]
    assert all(r["send_status"] == "sent" for r in routes)


def test_gonderim_hatasi_failed_olur():
    def bozuk_send(agent, payload):
        raise ConnectionError("ajan kapalı")

    routes = dispatch(GOREVLER, send=bozuk_send)
    assert all(r["send_status"] == "failed" for r in routes)
    assert "ajan kapalı" in routes[0]["error"]