"""
Master Agent çekirdeği (S1-05).

Bu modül iskeleti sağlar: bağımlılık enjeksiyonu, state yönetimi ve
`receive_requirement`. `break_down` / `dispatch` mantığı S1-06 kartındadır
ve task_breakdown.py ile dispatcher.py dosyalarına bağlanmıştır.
"""
import logging
from typing import Any, Protocol

from task_breakdown import break_down as _break_down
from dispatcher import dispatch as _dispatch

logger = logging.getLogger(__name__)

CATEGORIES = ("frontend", "backend", "database", "testing", "integration")

STATES = ("idle", "planning", "dispatching", "done", "error")

# Config'de `MIN_REQUIREMENT_LENGTH` yoksa kullanılacak tek varsayılan.
DEFAULT_MIN_REQUIREMENT_LENGTH = 10


class InvalidRequirementError(ValueError):
    """Gereksinim metni boş, çok kısa veya geçersiz tipte."""


class InvalidStateError(ValueError):
    """Tanımlı olmayan bir state atanmaya çalışıldı."""


class DatabaseInterface(Protocol):
    """Master Agent'ın DB'den beklediği minimal arayüz (S1-08 şeması hazır olunca
    bu arayüzü uygulayan bir sınıf yeterlidir)."""

    def save_requirement(self, text: str) -> str:
        """Gereksinimi kaydeder, requirement id'sini döndürür."""
        ...


def _get_setting(config: Any, name: str, default: Any = None) -> Any:
    """Config bir dict ya da modül/nesne olabilir; ikisini de destekler."""
    if isinstance(config, dict):
        return config.get(name, default)
    return getattr(config, name, default)


class MasterAgent:
    """Gereksinimi alır, alt görevlere böler ve hedef ajanlara yönlendirir."""

    def __init__(self, llm_client: Any, db: DatabaseInterface, config: Any,
                 send: Any = None, agents: Any = None) -> None:
        """Bağımlılıklar dışarıdan enjekte edilir (testte sahte nesne verilebilir).

        send   : gerçek gönderim fonksiyonu (S2-05: agent_client.HttpAgentClient);
                 verilmezse dispatcher.mock_send kullanılır.
        agents : aday ajan listesi ya da listeyi döndüren fonksiyon
                 (S2-05: DB'den agent_registry.load_worker_agents).
        """
        self.llm = llm_client
        self.db = db
        self.config = config
        self.send = send
        self.agents = agents
        self.state = "idle"  # idle | planning | dispatching | done | error

    @property
    def state(self) -> str:
        return self._state

    @state.setter
    def state(self, value: str) -> None:
        # Doğrudan atama da doğrulanır; geçersiz state kabul edilmez.
        self._set_state(value)

    def _set_state(self, new_state: str) -> None:
        """State'i doğrulayarak değiştirir ve geçişi loglar."""
        if new_state not in STATES:
            raise InvalidStateError(
                f"Geçersiz state: {new_state!r}. Geçerli değerler: {STATES}"
            )
        old_state = getattr(self, "_state", None)
        self._state = new_state
        logger.info("State geçişi: %s -> %s", old_state, new_state)

    @staticmethod
    def _clean(text: str) -> str:
        """Baştaki/sondaki boşlukları atar, ardışık boşlukları tek boşluğa indirir."""
        return " ".join(text.split())

    def receive_requirement(self, text: str) -> str:
        """Girdiyi temizler, doğrular ve DB'ye kaydeder.

        Başarılıysa requirement id'sini (str) döndürür ve state "planning" olur
        (sıradaki adım break_down). Geçersiz girdide `InvalidRequirementError`,
        DB hatasında DB'nin hatası fırlatılır; her iki durumda state "error" olur.
        """
        try:
            if not isinstance(text, str):
                raise InvalidRequirementError("Gereksinim metin (str) olmalıdır.")
            cleaned = self._clean(text)
            if not cleaned:
                raise InvalidRequirementError("Gereksinim boş olamaz.")
            min_len = _get_setting(
                self.config, "MIN_REQUIREMENT_LENGTH", DEFAULT_MIN_REQUIREMENT_LENGTH
            )
            if len(cleaned) < min_len:
                raise InvalidRequirementError(
                    f"Gereksinim çok kısa ({len(cleaned)} karakter); "
                    f"en az {min_len} karakter olmalı."
                )
            requirement_id = str(self.db.save_requirement(cleaned))
        except Exception as exc:
            logger.error("Gereksinim alınamadı: %s", exc)
            self._set_state("error")
            raise
        logger.info("Gereksinim kaydedildi (id=%s)", requirement_id)
        self._set_state("planning")
        return requirement_id

    def break_down(self, requirement: str) -> list:
        """S1-06: LLM ile gereksinimi alt görevlere böler."""
        try:
            return _break_down(self.llm, requirement)
        except Exception as exc:
            logger.error("Görev bölme başarısız: %s", exc)
            self._set_state("error")
            raise

    def dispatch(self, tasks: list) -> list:
        """S1-06 / S2-05: hedef ajanı belirler, payload hazırlar ve gönderir
        (send verilmediyse sahte gönderim).

        Çıktı: yönlendirme kayıtları listesi (DB'ye yazmak için kullanılır).
        State "dispatching" -> "done" (hata olursa "error") olur.
        """
        self._set_state("dispatching")
        try:
            kwargs = {"config": self.config}
            if self.send is not None:
                kwargs["send"] = self.send
            agents = self.agents() if callable(self.agents) else self.agents
            if agents is not None:
                kwargs["agents"] = agents
            routes = _dispatch(tasks, **kwargs)
        except Exception as exc:
            logger.error("Gönderim başarısız: %s", exc)
            self._set_state("error")
            raise
        self._set_state("done")
        return routes