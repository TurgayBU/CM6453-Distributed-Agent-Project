import sqlite3
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest
import requests

from agent_status import check_agent, refresh_all, mark_busy, mark_online

SCHEMA = (Path(__file__).resolve().parent.parent
          / "worker-agents" / "database-agent" / "db" / "schema.sql")


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    c.execute("INSERT INTO agents (agent_name, category) VALUES ('frontend-agent', 'frontend')")
    c.commit()
    yield c
    c.close()


def durum(conn):
    return conn.execute(
        "SELECT status FROM agents WHERE agent_name='frontend-agent'"
    ).fetchone()[0]


def test_acik_ajan_online():
    cevap = MagicMock(status_code=200)
    with patch("agent_status.requests.get", return_value=cevap):
        assert check_agent("http://x") == "online"


def test_kapali_ajan_offline():
    with patch("agent_status.requests.get", side_effect=requests.ConnectionError):
        assert check_agent("http://x") == "offline"


def test_refresh_db_yazar(conn):
    cevap = MagicMock(status_code=200)
    with patch("agent_status.requests.get", return_value=cevap):
        refresh_all(conn, {"frontend-agent": "http://x"})
    assert durum(conn) == "online"


def test_busy_ve_online(conn):
    mark_busy(conn, "frontend-agent")
    assert durum(conn) == "busy"
    mark_online(conn, "frontend-agent")
    assert durum(conn) == "online"

def test_heartbeat_busy_durumu_okunur(conn):
    """S2-08: ajan HEARTBEAT mesajında busy bildirirse DB'ye busy yazılır."""
    yanit = MagicMock(status_code=200)
    yanit.json.return_value = {"type": "HEARTBEAT", "agent_name": "frontend-agent", "status": "busy"}
    with patch("agent_status.requests.get", return_value=yanit):
        refresh_all(conn, {"frontend-agent": "http://x"})
    assert durum(conn) == "busy"
