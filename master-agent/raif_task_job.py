"""Bir ajan görevini (ör. backend) RAIF DGX'te GPU işi olarak çalıştıran betiği üretir.

Ajanın kendi kodu (worker-agents/...) sıkıştırılıp betiğe gömülür, görev ve bağlamı da
JSON olarak. İş, DGX'te bu kodu açar ve rolün run() fonksiyonunu çalıştırır: parça parça
yazım, canlı deneme ve sözleşme testleri her zamanki gibi; yalnızca model çağrıları DGX'teki
merkezi Ollama'ya gider. Sonuç (rolün döndürdüğü sözlük) /outputs/<ad>.json'a yazılır.

Betik yalnızca standart kütüphane kullanır; hiçbir şey indirmez, kurmaz.
"""
from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OLLAMA_URL = "http://document-ai-ollama:11434"
# Ajanın DGX'te ihtiyaç duyduğu dosyalar (rol + iskelet + ortak yardımcılar; backend'in
# sözleşme testleri testing ajanının iskeletini kullanır)
ROLE_FILES = {
    "backend": [
        "worker-agents/common/plan_parts.py",
        "worker-agents/common/codegen.py",
        "worker-agents/backend-agent/role.py",
        "worker-agents/backend-agent/scaffold.py",
        "worker-agents/testing-agent/role.py",
        "worker-agents/testing-agent/testing_scaffold.py",
        "worker-agents/testing-agent/unittest_report.py",
    ],
    "frontend": [
        "worker-agents/common/plan_parts.py",
        "worker-agents/common/codegen.py",
        "worker-agents/frontend-agent/role.py",
        "worker-agents/frontend-agent/frontend_scaffold.py",
    ],
    # testing, backend'in canlı kontrolünü (smoke_test) backend rolünden alır
    "testing": [
        "worker-agents/common/plan_parts.py",
        "worker-agents/common/codegen.py",
        "worker-agents/backend-agent/role.py",
        "worker-agents/backend-agent/scaffold.py",
        "worker-agents/testing-agent/role.py",
        "worker-agents/testing-agent/testing_scaffold.py",
        "worker-agents/testing-agent/unittest_report.py",
    ],
    "database": [
        "worker-agents/common/plan_parts.py",
        "worker-agents/common/codegen.py",
        "worker-agents/database-agent/role.py",
    ],
}
MAX_SCRIPT_BYTES = 1024 * 1024   # RAIF'in dosya yükleme sınırı (1 MiB)


def bundle(category: str, root: Path = ROOT) -> str:
    """Rol dosyalarının zip'i (base64)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in ROLE_FILES[category]:
            z.write(root / rel, rel)
    return base64.b64encode(buf.getvalue()).decode("ascii")


TEMPLATE = '''"""RAIF GPU job: CM6453 ajan görevi ({category}).

Üreten: master-agent/raif_task_job.py · {stamp}
Ajan kodu gömülü (zip); görev ve bağlam gömülü (JSON). Yalnızca merkezi Ollama'ya istek atar;
hiçbir şey indirmez, kurmaz. Sonuç: /outputs/{stem}.json
"""
import base64
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

OLLAMA = os.environ.get("CM_OLLAMA") or {ollama!r}
MODEL = {model!r}
CATEGORY = {category!r}
STEM = {stem!r}
NUM_CTX = {num_ctx}
NUM_PREDICT = {num_predict}
OUT = Path(os.environ.get("CM_OUTPUTS") or "/outputs")
BUNDLE = {bundle!r}
PAYLOAD = {payload!r}
THINK_RE = re.compile(r"<think>.*?</think>\\s*", re.S)


class DgxLLM:
    """Ajanların beklediği istemci: generate(prompt, json_mode, max_tokens) + usage().

    qwen3 düşünmeyi 'think: false' ve '/no_think' ile kapatmıyor: kod yazarken önce uzun bir
    akıl yürütme yazıp parça sınırında (1200 token) kesiliyordu, kod bloğu yarım kalıyordu
    (deneme 20261205-094946: 15 çağrıda 17085 token, 46 satır kod). qwen3'te düşünme kapalıyken
    şablonun yaptığı şey burada elle yapılır: istem ham (raw) ChatML olarak gönderilir ve cevap
    boş bir düşünce bloğuyla başlatılır. Her çağrının bitme sebebi ve cevabın başı kaydedilir."""

    def __init__(self):
        self.model, self.calls = MODEL, []
        self.qwen3 = MODEL.lower().startswith("qwen3:")
        # Kod isteğinde cevap kod bloğuyla başlatılır: model düşünmeye başlayamaz. Yapım 12'de
        # boş düşünce bloğuna rağmen düzeltme turlarında "Okay, let's see..." diye düşündü,
        # üç cevap 1200 token sınırında kesildi ve 5. parça eksik kaldı.
        # Dil, istemin istediği bloktan alınır ("Reply with exactly one ```javascript ...").
        self.code_lang = {{"backend": "python", "testing": "python", "frontend": "html",
                          "database": "sql"}}.get(CATEGORY)

    def generate(self, prompt, json_mode=True, max_tokens=None):
        payload = {{"model": MODEL, "stream": False,
                   "options": {{"num_ctx": NUM_CTX, "num_predict": int(max_tokens or NUM_PREDICT)}}}}
        asked = re.findall(r"exactly one ```(\\w+)", prompt)
        lang = asked[-1] if asked else self.code_lang
        prefill = "```" + lang + "\\n" if self.qwen3 and lang and not json_mode else ""
        if self.qwen3:
            payload["raw"] = True
            payload["prompt"] = ("<|im_start|>user\\n" + prompt + "<|im_end|>\\n"
                                 "<|im_start|>assistant\\n<think>\\n\\n</think>\\n\\n" + prefill)
        else:
            payload["prompt"] = prompt
        if json_mode:
            payload["format"] = "json"
        req = urllib.request.Request(OLLAMA + "/api/generate", data=json.dumps(payload).encode(),
                                     headers={{"Content-Type": "application/json"}})
        t0 = time.time()
        for wait in (10, 20, None):   # ortak Ollama geçici olarak 500 dönebiliyor (iş 42)
            try:
                with urllib.request.urlopen(req, timeout=900) as resp:
                    data = json.load(resp)
                break
            except urllib.error.HTTPError as exc:
                if exc.code < 500 or wait is None:
                    raise
                print(f"  Ollama {{exc.code}} döndü, {{wait}} sn sonra yeniden", flush=True)
            except urllib.error.URLError:
                if wait is None:
                    raise
                print(f"  Ollama'ya ulaşılamadı, {{wait}} sn sonra yeniden", flush=True)
            time.sleep(wait)
        ns = 1e9
        text = prefill + (data.get("response") or "")
        if "<think>" in text:   # yine de düşündüyse: düşünceyi at (kapanmamışsa ilk kod bloğuna kadar)
            text = THINK_RE.sub("", text)
            if "<think>" in text:
                text = text[text.find("```"):] if "```" in text else ""
        self.calls.append({{"prompt_tokens": data.get("prompt_eval_count") or 0,
                           "output_tokens": data.get("eval_count") or 0,
                           "prompt_seconds": (data.get("prompt_eval_duration") or 0) / ns,
                           "output_seconds": (data.get("eval_duration") or 0) / ns,
                           "seconds": time.time() - t0, "done_reason": data.get("done_reason"),
                           "head": text[:160]}})
        print(f"  model çağrısı {{len(self.calls)}}: {{data.get('eval_count')}} token, "
              f"{{time.time() - t0:.1f}} sn, bitiş: {{data.get('done_reason')}}", flush=True)
        return text.strip()

    def usage(self):
        keys = ("prompt_tokens", "output_tokens", "prompt_seconds", "output_seconds", "seconds")
        total = {{k: 0 for k in keys}}
        for call in self.calls:
            for k in keys:
                total[k] += call[k]
        total = {{k: round(v, 1) if isinstance(v, float) else v for k, v in total.items()}}
        out_s = total["output_seconds"]
        return {{"calls": len(self.calls), **total,
                "tokens_per_second": round(total["output_tokens"] / out_s, 1) if out_s else None,
                "cut_off": sum(1 for c in self.calls if c["done_reason"] == "length"),
                "per_call": [{{"tokens": c["output_tokens"], "done": c["done_reason"], "head": c["head"]}}
                             for c in self.calls]}}


def write(result):
    """Sonuç en son ve bir anda görünür (.part -> .json): Master dosyanın görünmesini bekliyor."""
    part = OUT / (STEM + ".part")
    part.write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(part, OUT / (STEM + ".json"))


sys.stdout.reconfigure(line_buffering=True)   # ajan rollerinin çıktısı da log'da canlı görünsün
print("CM6453 · ajan görevi:", CATEGORY, "· model:", MODEL, flush=True)
started = time.time()
llm = DgxLLM()
try:
    root = Path(tempfile.mkdtemp(prefix="cm6453_"))
    zipfile.ZipFile(io.BytesIO(base64.b64decode(BUNDLE))).extractall(root)
    sys.path.insert(0, str(root / "worker-agents" / "common"))
    spec = importlib.util.spec_from_file_location(CATEGORY + "_role",
                                                  root / "worker-agents" / (CATEGORY + "-agent") / "role.py")
    role = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(role)
    job = json.loads(base64.b64decode(PAYLOAD).decode("utf-8"))
    out = role.run(job["task"], job["context"], llm)
    if not isinstance(out, dict):
        raise TypeError("rol sözlük döndürmedi")
except Exception:  # noqa: BLE001  her hata sonuç dosyasına yazılır; Master görevi başkasına verir
    out = {{"status": "failed", "files": {{}}, "summary": "", "raif_error": traceback.format_exc()[-1500:],
           "error": "DGX'te görev çalıştırılamadı"}}
    print(out["raif_error"], flush=True)
out["llm_usage"] = llm.usage()
out["raif"] = {{"model": MODEL, "seconds": round(time.time() - started, 1)}}
write(out)
print(f"Bitti: {{out.get('status')}} · {{out.get('summary', '')}} · {{time.time() - started:.0f}} sn", flush=True)
'''


def build(category: str, task: dict, context: dict, model: str, stem: str,
          num_ctx: int = 16384, num_predict: int = 2000, root: Path = ROOT) -> str:
    if category not in ROLE_FILES:
        raise ValueError(f"RAIF'te çalıştırılamayan görev türü: {category}")
    payload = base64.b64encode(json.dumps({"task": task, "context": context}, ensure_ascii=False,
                                          default=str).encode("utf-8")).decode("ascii")
    code = TEMPLATE.format(category=category, stamp=datetime.now().strftime("%Y-%m-%d %H:%M"),
                           ollama=OLLAMA_URL, model=model, stem=stem, num_ctx=int(num_ctx),
                           num_predict=int(num_predict), bundle=bundle(category, root), payload=payload)
    if len(code.encode("utf-8")) > MAX_SCRIPT_BYTES:
        raise ValueError(f"iş betiği {len(code) // 1024} KB; RAIF'in yükleme sınırı 1 MiB")
    return code
