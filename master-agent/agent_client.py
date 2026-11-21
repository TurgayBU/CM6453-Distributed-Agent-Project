"""
Master Agent -> Worker Agent gerçek gönderim istemcisi (S2-05).

dispatcher.dispatch() için `send(target_agent, payload)` imzasına uyar:
görevi shared/protocol.py'deki TASK_ASSIGN mesajına çevirir, ajanın
POST /task adresine yollar ve dönen TASK_ACK'i kontrol eder.

Ajan görevi kabul ederse True döner. Ajana ulaşılamazsa, ajan reddederse
veya yanıt protokole uymazsa `DispatchError` fırlatılır; dispatcher bu
hatayı yakalayıp task_routing.error_message alanına yazar.
"""
import sys
from pathlib import Path
from typing import Callable, Optional

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared import protocol  # noqa: E402


class DispatchError(Exception):
    """Görev ajana iletilemedi veya ajan kabul etmedi."""


class HttpAgentClient:
    def __init__(self, endpoints: dict, timeout: float = 10,
                 post: Optional[Callable] = None, context: Optional[dict] = None) -> None:
        """endpoints: {"agent_melisa": "http://100.x.y.z:8101", ...}
        context  : (S3-05) her TASK_ASSIGN'a eklenecek ortak bilgi, ör.
                   {"requirement": "...", "llm": "mock"}. Payload'da "context"
                   varsa (S3-07: önceki görevlerin çıktıları) onunla birleştirilir."""
        self.endpoints = dict(endpoints)
        self.context = dict(context or {})
        self.timeout = timeout
        self._post = post or requests.post

    def url_for(self, agent_name: str) -> str:
        url = self.endpoints.get(agent_name)
        if not url:
            raise DispatchError(f"{agent_name} için adres tanımlı değil (config.AGENT_ENDPOINTS)")
        return url.rstrip("/")

    def build_message(self, payload: dict) -> dict:
        """dispatcher payload'ından ajana gidecek TASK_ASSIGN mesajı."""
        return protocol.make_task_assign(
            task_id=payload["task_id"],
            category=payload["task_type"],
            title=payload.get("title") or payload["description"],
            description=payload["description"],
            weights=payload.get("requirements") or {},
            context={**self.context, **(payload.get("context") or {})} or None,
        )

    def send(self, target_agent: str, payload: dict) -> bool:
        url = self.url_for(target_agent) + "/task"
        message = self.build_message(payload)
        try:
            response = self._post(url, json=message, timeout=self.timeout)
        except requests.RequestException as exc:
            raise DispatchError(f"{target_agent} ajanına ulaşılamadı: {exc}") from exc

        try:
            ack = protocol.validate_message(response.json(), expected_type=protocol.TASK_ACK)
        except (ValueError, protocol.ProtocolError) as exc:
            raise DispatchError(
                f"{target_agent} geçersiz yanıt verdi (HTTP {response.status_code}): {exc}"
            ) from exc

        if not ack["accepted"]:
            raise DispatchError(f"{target_agent} görevi reddetti: {ack.get('reason') or 'sebep yok'}")
        return True

    # dispatcher'a doğrudan `send=client` olarak verilebilsin.
    # (`__call__ = send` alt sınıfların send'ini atlardı; bu yüzden metot olarak yazıldı.)
    def __call__(self, target_agent: str, payload: dict) -> bool:
        return self.send(target_agent, payload)
