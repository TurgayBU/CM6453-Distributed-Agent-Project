LLM_UNREACHABLE = "llm_unreachable"
MODEL_MISSING = "model_missing"
VALIDATION_FAILED = "validation_failed"
TIMEOUT = "timeout"
AGENT_OFFLINE = "agent_offline"
ROLE_ERROR = "role_error"
INTEGRATION_MISMATCH = "integration_mismatch"  # S4-02: parçalar birbirine uymuyor

TRANSIENT = (LLM_UNREACHABLE, AGENT_OFFLINE, TIMEOUT)
NO_REASSIGN = (INTEGRATION_MISMATCH,)

HINTS = {
    LLM_UNREACHABLE: "Ollama kapalı görünüyor: ajanın bilgisayarında Ollama'yı başlatın.",
    MODEL_MISSING: "Model indirilmemiş: ajanın bilgisayarında 'ollama pull <model>' çalıştırın.",
    VALIDATION_FAILED: "Model, denemelerin hiçbirinde kontrolleri geçen kod üretemedi: daha güçlü "
                       "bir model seçin ya da gereksinimi sadeleştirip tekrar çalıştırın.",
    TIMEOUT: "Ajandan zamanında sonuç gelmedi: ajan yavaş ya da kapalı olabilir.",
    AGENT_OFFLINE: "Ajan görev sırasında kapandı: ajanın bilgisayarını kontrol edin.",
    ROLE_ERROR: "Ajanın rol kodunda beklenmeyen hata: ajan loglarına bakın.",
    INTEGRATION_MISMATCH: "Üretilen parçalar birbirine uymuyor: ayrıntılar projedeki "
                          "integration/report.md raporunda.",
}


def classify_failure(error, category=None):
    result = _classify(error)
    # Integration Agent'ın "başarısız" sonucu çoğunlukla bulduğu uyumsuzluklardır (ör.
    # "frontend GET /api/authors çağırıyor, backend'de böyle bir endpoint yok"); rol hatası değil
    if category == "integration" and result == ROLE_ERROR:
        return INTEGRATION_MISMATCH
    return result


def _classify(error):
    text = str(error).lower()
    # Rollerin "N denemede geçerli kod üretilemedi; son sebep: ..." mesajı önce bakılır:
    # son sebep "connection refused" ya da "timeout" içerebilir ama bu üretilen kodun
    # hatasıdır, Ollama'nın değil; aynı ajanda tekrar denenmemeli.
    if "denemede geçerli" in text or "üretilemedi" in text:
        return VALIDATION_FAILED
    if "zaman aşımı" in text or "timeout" in text or "timed out" in text:
        return TIMEOUT
    if ("not found" in text and "model" in text) or "pull" in text:
        return MODEL_MISSING
    if "bağlanılamadı" in text or "connection refused" in text or "ollama" in text:
        return LLM_UNREACHABLE
    if "offline" in text or "heartbeat" in text or "çevrimdışı" in text or "ulaşılamadı" in text:
        return AGENT_OFFLINE
    if "geçerli bir alt görev" in text or "validation" in text or "doğrulama" in text:
        return VALIDATION_FAILED
    return ROLE_ERROR


def is_transient(failure_type):
    return failure_type in TRANSIENT


def can_reassign(failure_type):
    return failure_type not in NO_REASSIGN


def hint_for(failure_type):
    return HINTS.get(failure_type, HINTS[ROLE_ERROR])