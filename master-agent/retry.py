import time

from failure_types import classify_failure, is_transient


def retry_transient(func, max_attempts=3, base_delay=1.0, sleep=time.sleep):
    """func'u çalıştırır.
    Geçici hatada (llm_unreachable, agent_offline, timeout) artan beklemeyle
    tekrar dener (1s, 2s, 4s...). Geçici olmayan hatada (validation_failed,
    role_error, model_missing) hemen bırakır.
    Başarılıysa sonucu döndürür; olmazsa son hatayı fırlatır.
    Hata nesnesine failure_type ve attempts alanları eklenir."""
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            return func()
        except Exception as exc:
            failure_type = classify_failure(exc)
            exc.failure_type = failure_type
            exc.attempts = attempt
            last_error = exc
            if not is_transient(failure_type) or attempt == max_attempts:
                raise
            sleep(base_delay * (2 ** (attempt - 1)))
    raise last_error