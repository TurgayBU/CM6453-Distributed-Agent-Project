"""RAIF DGX'teki modeli Sprint 2'nin zor ölçümüyle (model_eval/model_eval_zor.py) puanlar.

Ekip panelindeki Coding / Reasoning / Context puanları
worker-agents/database-agent/db/model_eval_zor_sonuclari.json'dan gelir. DGX'teki qwen3:30b-a3b
bu ölçümden geçmediği için kartta ortalama puan (60) görünüyordu ve görev dağıtımı onu
"ortalama bir model" sanıyordu. Bu betik ölçümü DGX'te bir GPU işi olarak çalıştırır ve sonucu
o dosyaya ekler (aynı modelin eski satırı yenisiyle değişir).

    python3 master-agent/raif_olc.py                  # ayardaki model (qwen3:30b-a3b)
    python3 master-agent/raif_olc.py qwen3:8b         # başka bir DGX modeli

İş betiği yalnızca merkezi Ollama'ya istek atar; requests yerine küçük bir urllib karşılığı
kullanır (DGX'te paket kurulmaz). qwen3'te düşünme ajanlardaki gibi kapatılır: ham ChatML +
boş düşünce bloğu. Sonuç satırının adı "<model> (no-think)" olur; ekip havuzu bunu modelle eşler.
Master açıksa yeni puanlar Master yeniden başlatılınca kartlara gelir.
"""
import base64
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "master-agent"))

import raif_client  # noqa: E402
from raif_task_job import OLLAMA_URL  # noqa: E402

EVAL_SCRIPT = ROOT / "model_eval" / "model_eval_zor.py"
RESULTS = ROOT / "worker-agents" / "database-agent" / "db" / "model_eval_zor_sonuclari.json"

# DGX'te requests yok; ölçüm betiğinin kullandığı kadarı (post/get, json, hatalar)
REQUESTS_SHIM = '''"""requests'in ölçüm betiğinin kullandığı kadarı (urllib ile)."""
import json as _json
import urllib.error
import urllib.request


class RequestException(Exception):
    pass


class HTTPError(RequestException):
    pass


class _Resp:
    def __init__(self, code, body):
        self.status_code, self.text = code, body.decode("utf-8", "replace")

    def json(self):
        return _json.loads(self.text)


def _send(req, timeout):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _Resp(r.status, r.read())
    except urllib.error.HTTPError as e:
        return _Resp(e.code, e.read())
    except (urllib.error.URLError, OSError) as e:
        raise RequestException(str(e))


def post(url, json=None, timeout=None):
    req = urllib.request.Request(url, data=_json.dumps(json).encode(),
                                 headers={"Content-Type": "application/json"})
    return _send(req, timeout)


def get(url, timeout=None):
    return _send(urllib.request.Request(url), timeout)
'''

TEMPLATE = '''"""RAIF GPU job: CM6453 model ölçümü (model_eval_zor) · {stamp}

Üreten: master-agent/raif_olc.py. Yalnızca merkezi Ollama'ya istek atar. Sonuç: /outputs/{stem}.json
"""
import base64
import json
import os
import re
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

OLLAMA = os.environ.get("CM_OLLAMA") or {ollama!r}
MODEL = {model!r}
STEM = {stem!r}
OUT = Path(os.environ.get("CM_OUTPUTS") or "/outputs")
EVAL = {eval_src!r}
SHIM = {shim!r}
THINK_RE = re.compile(r"<think>.*?</think>\\s*", re.S)


def write(result):
    part = OUT / (STEM + ".part")
    part.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(part, OUT / (STEM + ".json"))


# Docker'da çıktı terminale gitmez, Python ara belleğe alır: ölçümün kendi satırları ("[1/3] Coding")
# iş bitene kadar log'da görünmüyordu (iş 48). Satır satır yazılsın.
sys.stdout.reconfigure(line_buffering=True)
print("CM6453 · model ölçümü:", MODEL, flush=True)
started = time.time()
work = Path(tempfile.mkdtemp(prefix="cm6453_eval_"))
(work / "model_eval_zor.py").write_text(base64.b64decode(EVAL).decode("utf-8"), encoding="utf-8")
(work / "requests.py").write_text(SHIM, encoding="utf-8")
sys.path.insert(0, str(work))
os.chdir(work)
try:
    import model_eval_zor as ev
    ev.OLLAMA = OLLAMA

    def ask(model, prompt, json_mode=False):
        """Ölçümün ask'ı; qwen3'te düşünme ajanlardaki gibi kapalı (ham ChatML + boş düşünce)."""
        # İş 48: num_ctx 4096 ve cevap sınırı yokken uzun istemde Ollama bağlamı kaydırıp durmadan
        # yazdı; iş 20 dakikada bitmedi. Ajanlardaki pencere (yeniden yükleme olmasın) + cevap sınırı.
        payload = {{"model": model, "stream": False,
                   "options": {{"temperature": 0.2, "num_ctx": 16384, "num_predict": 3000}}}}
        # Kod sorusunda cevap ajanlardaki gibi kod bloğuyla başlatılır: qwen3 boş düşünce bloğuna
        # rağmen önce düz metinle düşünüp sınıra takılıyordu (ölçüm 1: coding 17).
        qwen3 = model.lower().startswith("qwen3:")
        prefill = "```python\\n" if qwen3 and not json_mode and "```python" in prompt else ""
        if qwen3:
            payload["raw"] = True
            payload["prompt"] = ("<|im_start|>user\\n" + prompt + "<|im_end|>\\n"
                                 "<|im_start|>assistant\\n<think>\\n\\n</think>\\n\\n" + prefill)
        else:
            payload["prompt"] = prompt
            payload["think"] = False
        if json_mode:
            payload["format"] = "json"
        req = urllib.request.Request(OLLAMA + "/api/generate", data=json.dumps(payload).encode(),
                                     headers={{"Content-Type": "application/json"}})
        start = time.time()
        for wait in (10, 20, None):   # ortak Ollama geçici olarak 500 dönebiliyor
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    data = json.load(r)
                break
            except urllib.error.HTTPError as exc:
                if exc.code < 500 or wait is None:
                    raise ev.requests.HTTPError(f"{{exc.code}}: {{exc.reason}}")
            except TimeoutError as exc:   # zaman aşımı yeniden denenmez: soru sıfır puan alır
                raise ev.requests.RequestException("zaman aşımı: " + str(exc))
            except (urllib.error.URLError, OSError) as exc:
                if wait is None or "timed out" in str(exc):
                    raise ev.requests.RequestException(str(exc))
            print(f"  Ollama hata verdi, {{wait}} sn sonra yeniden", flush=True)
            time.sleep(wait)
        raw = prefill + (data.get("response") or "")
        ev.HIDDEN_THINK_CHARS[0] += sum(len(m) for m in THINK_RE.findall(raw))
        print(f"  çağrı: {{data.get('eval_count')}} token, {{time.time() - start:.0f}} sn, "
              f"bitiş: {{data.get('done_reason')}}", flush=True)
        text = THINK_RE.sub("", raw).strip()
        tps = None
        if data.get("eval_count") and data.get("eval_duration"):
            tps = round(data["eval_count"] / (data["eval_duration"] / 1e9), 1)
        return text, time.time() - start, tps

    ev.ask = ask
    # Kodlama puanı neden kırıldı (yasaklı kullanım, çalışmayan kod, ...) sonuçla birlikte döner
    detail = []
    _checks = ev.run_checks

    def run_checks(code, task, timeout=20):
        passed, total, note = _checks(code, task, timeout)
        detail.append({{"task": task.get("name"), "passed": passed, "total": total, "note": note,
                       "code": code[:3000]}})
        return passed, total, note
    ev.run_checks = run_checks
    sys.argv = ["model_eval_zor.py", MODEL, "--no-think"]
    ev.main()
    rows = json.loads(ev.OUT_FILE.read_text(encoding="utf-8"))
    row = [r for r in rows if r.get("model") == MODEL + " (no-think)"][-1]
    answers = {{f.stem: f.read_text(encoding="utf-8")[:6000] for f in sorted(ev.DEBUG_DIR.glob("*.txt"))}}
    result = {{"status": "done", "row": row, "seconds": round(time.time() - started, 1),
              "coding_detail": detail, "answers": answers}}
except BaseException:  # noqa: BLE001  sys.exit dahil: sonuç dosyası her durumda yazılır
    result = {{"status": "failed", "error": traceback.format_exc()[-1500:]}}
    print(result["error"], flush=True)
write(result)
print("Bitti:", result.get("status"), f"{{time.time() - started:.0f}} sn", flush=True)
'''


def build(model: str, stem: str, eval_path: Path = EVAL_SCRIPT) -> str:
    src = base64.b64encode(eval_path.read_bytes()).decode("ascii")
    return TEMPLATE.format(stamp=datetime.now().strftime("%Y-%m-%d %H:%M"), ollama=OLLAMA_URL,
                           model=model, stem=stem, eval_src=src, shim=REQUESTS_SHIM)


def merge(row: dict, path: Path = RESULTS) -> list:
    """Ölçüm satırını sonuç dosyasına ekler; aynı modelin eski satırı çıkarılır."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        rows = []
    rows = [r for r in rows if r.get("model") != row["model"]] + [row]
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rows


DETAIL_DIR = ROOT / "model_eval" / "dgx_olcum"


def save_detail(model: str, result: dict, folder: Path = DETAIL_DIR) -> Path:
    """Modelin cevapları ve kodlama kontrol notları: puan neden düştü, buradan bakılır."""
    out = folder / "".join(ch if ch.isalnum() else "_" for ch in model)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in (result.get("answers") or {}).items():
        (out / f"{name}.txt").write_text(text, encoding="utf-8")
    (out / "kodlama_kontrolleri.json").write_text(
        json.dumps(result.get("coding_detail") or [], ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def measure(model: str, conf: dict, say=print, run_job=None) -> dict:
    stem = "cm_olc_" + "".join(ch if ch.isalnum() else "_" for ch in model) + time.strftime("_%H%M%S")
    run_job = run_job or raif_client.run_job
    raw = run_job(conf, build(model, stem), stem, say, what="ölçüm", timeout_min=20)
    if raw is None:
        raise RuntimeError("RAIF işi sonuç vermedi")
    result = json.loads(raw)
    if result.get("status") != "done":
        raise RuntimeError("ölçüm DGX'te başarısız: " + str(result.get("error"))[-600:])
    merge(result["row"])
    save_detail(model, result)
    return result["row"]


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="RAIF DGX modelini zor ölçümle puanlar")
    ap.add_argument("model", nargs="?", help="DGX'teki model (varsayılan: shared/raif_local.json'daki)")
    args = ap.parse_args(argv)
    conf = raif_client.settings()
    if not conf:
        print("shared/raif_local.json yok ya da eksik (örnek: shared/raif_local.example.json)")
        return 1
    model = args.model or conf["model"]
    try:
        row = measure(model, conf)
    except Exception as exc:  # noqa: BLE001
        print("Ölçüm yapılamadı:", exc)
        return 1
    for d in json.loads((DETAIL_DIR / "".join(ch if ch.isalnum() else "_" for ch in model)
                         / "kodlama_kontrolleri.json").read_text(encoding="utf-8")):
        print(f"  coding:{d['task']}: {d['passed']}/{d['total']}" + (f" -> {d['note']}" if d["note"] else ""))
    print(f"\n{row['model']}: coding {row['coding']} · reasoning {row['reasoning']} · context {row['context']}"
          f" · {row.get('token_per_sn')} tok/sn")
    print(f"Yazıldı: {RESULTS.relative_to(ROOT)} (Master'ı yeniden başlatınca kartlarda görünür)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
