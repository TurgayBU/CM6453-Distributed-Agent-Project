"""
Master Agent çekirdeği (S1-05).

Bu modül yalnızca iskeleti sağlar: bağımlılık enjeksiyonu, state yönetimi ve
`receive_requirement`. `break_down` / `dispatch` mantığı S1-06 kartındadır.
"""
import logging
from typing import Any, Protocol

from task_breakdown import break_down as run_break_down
from dispatcher import dispatch as run_dispatch

logger = logging.getLogger(__name__)

CATEGORIES = ("frontend", "backend", "database", "testing")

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

    def __init__(self, llm_client: Any, db: DatabaseInterface, config: Any) -> None:
        """Bağımlılıklar dışarıdan enjekte edilir (testte sahte nesne verilebilir)."""
        self.llm = llm_client
        self.db = db
        self.config = config
        self.last_routes: list = []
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
        """S1-06 kartı: LLM ile gereksinimi alt görevlere böler.

        Girdi: temizlenmiş gereksinim metni (str).
        Çıktı: görev dict listesi. Her dict'te `category` (CATEGORIES içinden),
        `title`, `description` ve `priority` alanları bulunmalıdır; dört kategori
        de en az bir kez yer almalıdır.
        """
        try:
            tasks = run_break_down(self.llm, requirement)
        except Exception as exc:
            logger.error("Görev bölme başarısız: %s", exc)
            self._set_state("error")
            raise
        logger.info("Gereksinim %d alt göreve bölündü", len(tasks))
        return tasks

    def dispatch(self, tasks: list) -> None:
        """S1-06 kartı: hedef ajanı belirler, payload'ı DB'ye yazar, sahte gönderim yapar.

        Girdi: `break_down` çıktısı (her görevde geçerli `category` zorunlu).
        Çıktı: yok; state "dispatching" -> "done" (hata olursa "error") olmalıdır.
        """
        self._set_state("dispatching")
        try:
            routes = run_dispatch(tasks)
        except Exception as exc:
            logger.error("Gönderim başarısız: %s", exc)
            self._set_state("error")
            raise
        self.last_routes = routes

        failed = [r for r in routes if r["send_status"] != "sent"]
        if failed:
            logger.error("%d/%d görev gönderilemedi", len(failed), len(routes))
            self._set_state("error")
            return
        logger.info("%d görev hedef ajanlara gönderildi", len(routes))
        self._set_state("done")