import pytest

from retry import retry_transient
from failure_types import TIMEOUT, VALIDATION_FAILED


def test_ilk_denemede_basarili():
    assert retry_transient(lambda: "ok", sleep=lambda s: None) == "ok"


def test_gecici_hata_sonra_duzelir():
    sayac = {"n": 0}
    bekleme = []

    def f():
        sayac["n"] += 1
        if sayac["n"] < 3:
            raise ConnectionError("Ollama'ya bağlanılamadı")
        return "ok"

    assert retry_transient(f, sleep=bekleme.append) == "ok"
    assert sayac["n"] == 3
    assert bekleme == [1.0, 2.0]  # artan bekleme (backoff)


def test_gecici_hata_limit_asilirsa_hata():
    def f():
        raise TimeoutError("timeout")

    with pytest.raises(TimeoutError) as e:
        retry_transient(f, max_attempts=2, sleep=lambda s: None)
    assert e.value.failure_type == TIMEOUT
    assert e.value.attempts == 2


def test_dogrulama_hatasi_tekrar_denenmez():
    sayac = {"n": 0}

    def f():
        sayac["n"] += 1
        raise ValueError("LLM geçerli bir alt görev listesi üretemedi")

    with pytest.raises(ValueError) as e:
        retry_transient(f, sleep=lambda s: None)
    assert sayac["n"] == 1
    assert e.value.failure_type == VALIDATION_FAILED