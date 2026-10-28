"""S2-08: Master <-> Agent mesaj protokolü testleri."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared import protocol  # noqa: E402


def test_task_assign_gecerli_mesaj_uretir():
    msg = protocol.make_task_assign("t1", "frontend", "Form", "Giriş formu",
                                    weights={"coding": 0.7, "reasoning": 0.2, "context": 0.1})
    assert msg["type"] == protocol.TASK_ASSIGN
    assert msg["protocol_version"] == protocol.PROTOCOL_VERSION
    assert msg["weights"]["coding"] == 0.7
    assert "timestamp" in msg


def test_ack_heartbeat_result_mesajlari():
    assert protocol.make_task_ack("t1", "agent_a", True)["accepted"] is True
    hb = protocol.make_heartbeat("agent_a", "busy", category="backend", current_task="t1")
    assert hb["status"] == "busy" and hb["current_task"] == "t1"
    assert protocol.make_task_result("t1", "agent_a", "done", output="ok")["status"] == "done"


@pytest.mark.parametrize("bozuk, beklenen", [
    ("metin", "dict"),
    ({"type": "BILINMEYEN", "protocol_version": "1.0"}, "Bilinmeyen"),
    ({"type": "HEARTBEAT", "protocol_version": "0.1", "agent_name": "a", "status": "online"}, "sürüm"),
    ({"type": "HEARTBEAT", "protocol_version": "1.0", "status": "online"}, "eksik"),
    ({"type": "HEARTBEAT", "protocol_version": "1.0", "agent_name": "a", "status": "uyuyor"}, "durum"),
    ({"type": "TASK_ASSIGN", "protocol_version": "1.0", "task_id": "t", "category": "mobil",
      "title": "x", "description": "y"}, "kategori"),
    ({"type": "TASK_ACK", "protocol_version": "1.0", "task_id": "t", "agent_name": "a",
      "accepted": "evet"}, "accepted"),
])
def test_gecersiz_mesajlar_reddedilir(bozuk, beklenen):
    with pytest.raises(protocol.ProtocolError, match=beklenen):
        protocol.validate_message(bozuk)


def test_beklenen_tip_kontrolu():
    hb = protocol.make_heartbeat("a", "online")
    with pytest.raises(protocol.ProtocolError, match="Beklenen"):
        protocol.validate_message(hb, expected_type=protocol.TASK_ACK)
