import requests


class LLMError(Exception):
    """Ollama ile ilgili her türlü hata."""


class OllamaClient:
    def __init__(self, model, base_url="http://127.0.0.1:11434", timeout=120, think=None,
                 num_ctx=None):
        """think: False/True ise Ollama'ya "think" alanı gönderilir (qwen3.5 gibi
        düşünen modeller için); None ise hiç gönderilmez.
        num_ctx: bağlam uzunluğu (token). Verilmezse config.OLLAMA_NUM_CTX. Ollama'nın
        varsayılanı 2048-4096; daha uzun prompt'un BAŞI sessizce kesilir (backend prompt'u:
        gereksinim + kurallar + iskelet + önceki kod bunu aşıyordu, model kuralları görmüyordu)."""
        self.model = model
        self.think = think
        if num_ctx is None:
            try:
                from shared import config
                num_ctx = getattr(config, "OLLAMA_NUM_CTX", None)
            except ImportError:
                num_ctx = None
        self.num_ctx = num_ctx
        self.base_url = base_url
        self.timeout = timeout
        self.calls = []  # her çağrının Ollama'nın bildirdiği token sayıları ve süreleri
        self.last_truncated = False  # son cevap çıktı sınırında mı kesildi (done_reason == "length")

    def _record(self, data: dict) -> None:
        """Ollama cevabındaki ölçümler (süreler nanosaniye): prompt okuma ve cevap yazma
        ayrı ayrı. Böylece sürenin nereye gittiği tahmin değil ölçüm olur."""
        try:
            ns = 1e9
            self.calls.append({
                "prompt_tokens": int(data.get("prompt_eval_count") or 0),
                "output_tokens": int(data.get("eval_count") or 0),
                "prompt_seconds": round((data.get("prompt_eval_duration") or 0) / ns, 1),
                "output_seconds": round((data.get("eval_duration") or 0) / ns, 1),
                "seconds": round((data.get("total_duration") or 0) / ns, 1),
            })
        except (TypeError, ValueError, AttributeError):
            pass

    def usage(self) -> dict:
        """Bu istemcinin bütün çağrılarının toplamı (rapor için)."""
        total = {k: 0 for k in ("prompt_tokens", "output_tokens", "prompt_seconds", "output_seconds", "seconds")}
        for call in self.calls:
            for key in total:
                total[key] += call.get(key) or 0
        total = {k: round(v, 1) if isinstance(v, float) else v for k, v in total.items()}
        out_s = total["output_seconds"]
        return {"calls": len(self.calls), **total,
                "tokens_per_second": round(total["output_tokens"] / out_s, 1) if out_s else None}

    def health_check(self):
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=5)
            return r.status_code == 200
        except requests.RequestException:
            return False

    def generate(self, prompt, json_mode=True, max_tokens=None):
        """json_mode=True: Ollama'dan JSON cevap istenir (görev bölme için).
        Kod üretirken False verilmeli; JSON zorlaması kodu bir JSON alanına
        sarıp bozar (Sprint 2 model testlerinde görüldü)."""
        payload = {"model": self.model, "prompt": prompt, "stream": False}
        options = {}
        if self.num_ctx:
            options["num_ctx"] = int(self.num_ctx)
        # Çıktı sınırı: küçük modeller bazen kendini tekrar eden bir döngüye girer ve zaman aşımına
        # kadar yazar (tam deneme 162326: testing tek çağrıda 14 dk). max_tokens verilmezse
        # config.OLLAMA_NUM_PREDICT (tek seferde bütün dosya yazılırken de yetecek kadar).
        limit = max_tokens
        if limit is None:
            try:
                from shared import config
                limit = getattr(config, "OLLAMA_NUM_PREDICT", None)
            except ImportError:
                limit = None
        if limit:
            options["num_predict"] = int(limit)
        if options:
            payload["options"] = options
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
            data = r.json()
            self._record(data)
            self.last_truncated = data.get("done_reason") == "length"
            return data["response"]
        except requests.ConnectionError:
            raise LLMError("Ollama'ya bağlanılamadı. Ollama açık mı?")
        except requests.Timeout:
            raise LLMError("Ollama zaman aşımına uğradı.")
        except (requests.RequestException, KeyError) as e:
            raise LLMError(f"Ollama hatası: {e}")