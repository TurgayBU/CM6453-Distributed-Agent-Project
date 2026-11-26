import requests


class LLMError(Exception):
    """Ollama ile ilgili her türlü hata."""


class OllamaClient:
    def __init__(self, model, base_url="http://127.0.0.1:11434", timeout=120, think=None):
        """think: False/True ise Ollama'ya "think" alanı gönderilir (qwen3.5 gibi
        düşünen modeller için); None ise hiç gönderilmez."""
        self.model = model
        self.think = think
        self.base_url = base_url
        self.timeout = timeout

    def health_check(self):
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=5)
            return r.status_code == 200
        except requests.RequestException:
            return False

    def generate(self, prompt, json_mode=True):
        """json_mode=True: Ollama'dan JSON cevap istenir (görev bölme için).
        Kod üretirken False verilmeli; JSON zorlaması kodu bir JSON alanına
        sarıp bozar (Sprint 2 model testlerinde görüldü)."""
        payload = {"model": self.model, "prompt": prompt, "stream": False}
        if json_mode:
            payload["format"] = "json"
        if self.think is not None:
            payload["think"] = self.think
        try:
            r = requests.post(
                f"{self.base_url}/api/generate",
                json=payload,
                timeout=self.timeout,
            )
            if getattr(r, "status_code", 200) == 400 and "think" in payload and \
                    "think" in str(getattr(r, "text", "")).lower():
                # Düşünme modu olmayan model (gemma3, qwen2.5-coder) "think" alanını reddederse
                # alansız tekrar dene ve bu model için bir daha gönderme
                self.think = None
                payload.pop("think")
                r = requests.post(f"{self.base_url}/api/generate", json=payload,
                                  timeout=self.timeout)
            r.raise_for_status()
            return r.json()["response"]
        except requests.ConnectionError:
            raise LLMError("Ollama'ya bağlanılamadı. Ollama açık mı?")
        except requests.Timeout:
            raise LLMError("Ollama zaman aşımına uğradı.")
        except (requests.RequestException, KeyError) as e:
            raise LLMError(f"Ollama hatası: {e}")