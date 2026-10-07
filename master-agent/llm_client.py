import requests


class LLMError(Exception):
    """Ollama ile ilgili her türlü hata."""


class OllamaClient:
    def __init__(self, model, base_url="http://localhost:11434", timeout=120):
        self.model = model
        self.base_url = base_url
        self.timeout = timeout

    def health_check(self):
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=5)
            return r.status_code == 200
        except requests.RequestException:
            return False

    def generate(self, prompt):
        try:
            r = requests.post(
                f"{self.base_url}/api/generate",
                json={
                    "model": self.model,
                    "prompt": prompt,
                    "stream": False,
                    "format": "json",
                },
                timeout=self.timeout,
            )
            r.raise_for_status()
            return r.json()["response"]
        except requests.ConnectionError:
            raise LLMError("Ollama'ya bağlanılamadı. Ollama açık mı?")
        except requests.Timeout:
            raise LLMError("Ollama zaman aşımına uğradı.")
        except (requests.RequestException, KeyError) as e:
            raise LLMError(f"Ollama hatası: {e}")