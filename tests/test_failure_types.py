from failure_types import (classify_failure, is_transient, hint_for,
                           TIMEOUT, LLM_UNREACHABLE, VALIDATION_FAILED,
                           MODEL_MISSING, AGENT_OFFLINE, ROLE_ERROR)


def test_zaman_asimi():
    assert classify_failure("Zaman aşımı: 900 sn içinde ajandan sonuç gelmedi") == TIMEOUT


def test_ollama_kapali():
    assert classify_failure("Ollama'ya bağlanılamadı. Ollama açık mı?") == LLM_UNREACHABLE


def test_dogrulama():
    assert classify_failure(ValueError("LLM geçerli bir alt görev listesi üretemedi")) == VALIDATION_FAILED


def test_model_yok():
    assert classify_failure("model 'gemma3:4b' not found, try pulling it first") == MODEL_MISSING


def test_ajan_offline():
    assert classify_failure("agent offline: heartbeat lost") == AGENT_OFFLINE


def test_bilinmeyen_role_error():
    assert classify_failure(KeyError("x")) == ROLE_ERROR


def test_gecici_hatalar():
    assert is_transient(TIMEOUT) and is_transient(LLM_UNREACHABLE)
    assert not is_transient(VALIDATION_FAILED)


def test_ipucu_var():
    assert "ollama pull" in hint_for(MODEL_MISSING)


def test_integration_uyumsuzlugu_rol_hatasi_sayilmaz():
    from failure_types import INTEGRATION_MISMATCH, ROLE_ERROR, TIMEOUT, classify_failure
    msg = "frontend GET /api/authors çağırıyor, backend'de böyle bir endpoint yok"
    assert classify_failure(msg, "integration") == INTEGRATION_MISMATCH
    assert classify_failure(msg) == ROLE_ERROR
    assert classify_failure("zaman aşımı", "integration") == TIMEOUT
