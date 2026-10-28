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


# --- S2-04 Dispatch Entegrasyon Testleri (10) ---

def test_dispatch_entegrasyonu_selection_icerir():
    """10a. dispatch() çağrıldığında her rota için SelectionResult nesnesi ve hedef ajan doğru üretilir."""
    routes = dispatch(GOREVLER)
    for r in routes:
        assert "selection" in r
        assert r["selection"].agent_id == r["target_agent"]
        assert r["selection"].score > 0
        assert r["send_status"] == "sent"


def test_dispatch_uygun_ajan_yoksa_failed_ve_db_yazilir():
    """10b. Uygun ajan bulunamadığında task failed olur ve DB'ye task_routing.dispatch_status='failed' yazılır."""
    import sqlite3
    from pathlib import Path
    from db_writer import save_run

    schema_path = (
        Path(__file__).resolve().parent.parent
        / "worker-agents" / "database-agent" / "db" / "schema.sql"
    )
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema_path.read_text(encoding="utf-8"))

    tek_gorev = [{"category": "frontend", "title": "Arayüz", "description": "Form"}]
    # Hiç ajan yok (agents=[])
    routes = dispatch(tek_gorev, agents=[])

    assert len(routes) == 1
    assert routes[0]["target_agent"] is None
    assert routes[0]["send_status"] == "failed"
    assert "uygun" in routes[0]["error"]
    assert routes[0]["task"].status == "failed"

    # DB'ye kaydetme kontrolü
    save_run(conn, "Örnek gereksinim metni", tek_gorev, routes)

    row = conn.execute(
        "SELECT dispatch_status, error_message FROM task_routing LIMIT 1"
    ).fetchone()
    assert row is not None
    assert row[0] == "failed"
    assert "uygun" in row[1]

    conn.close()