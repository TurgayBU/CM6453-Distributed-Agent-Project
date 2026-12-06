"""RAIF DGX Spark için plan işi hazırlar (Sprint 5).

Planı (analiz) üniversitenin DGX Spark sunucusundaki daha büyük bir modele yaptırmak için
tek dosyalık bir GPU job betiği üretir. RAIF'te Ollama merkezi olarak çalışıyor
(http://document-ai-ollama:11434), bu yüzden job içinde kurulum gerekmez.

    python3 raif_hazirla.py "Kütüphane uygulaması: kitap ekle, listele, sil; ..."
    python3 raif_hazirla.py --model qwen3:8b "..."

Üretilen raif_plan_job.py dosyası RAIF'te Project Files > workspace altına yüklenir ve
Jobs sayfasından çalıştırılır. İş bitince /outputs/analiz.json indirilir ve:

    python3 tam_deneme.py --parca --analiz analiz.json --gereksinim "<aynı gereksinim>"

Plan bu analizden kurulur; belgeler, backend, frontend ve testler normal akışta üretilir.
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "master-agent"))
sys.path.insert(0, str(ROOT))

from build_plan import analysis_prompt  # noqa: E402

OLLAMA_URL = "http://document-ai-ollama:11434"
DEFAULT_MODEL = "qwen3:30b-a3b"
OUT_FILE = ROOT / "raif_plan_job.py"

TEMPLATE = '''"""RAIF GPU job: proje planının analiz adımı (CM6453).

Bu dosyayı RAIF'te Project Files > workspace altına yükleyip Jobs sayfasından çalıştırın.
Sonuç: /outputs/analiz.json (ve job log'u). Dosya yalnızca merkezi Ollama'ya istek atar;
hiçbir şey indirmez, kurmaz ve paylaşılan model deposuna dokunmaz.

Üreten: raif_hazirla.py · {stamp}
"""
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

OLLAMA = {ollama!r}
MODEL = {model!r}
REQUIREMENT = {requirement!r}
PROMPT = {prompt!r}
NUM_CTX = {num_ctx}
NUM_PREDICT = {num_predict}
OUT_JSON = {out_json!r}
OUT_RAW = {out_raw!r}
OUT_INFO = {out_info!r}


def ask(model, prompt):
    # format=json: Ollama cevabı JSON dilbilgisiyle sınırlar. qwen3 "think": False'u yok sayıp
    # akıl yürütmeyi düz metin olarak yazabiliyor (job 28: 4000 token düşünce, JSON yarım kaldı).
    # "/no_think" qwen3'ün kendi düşünmeyi kapatma anahtarı.
    payload = {{"model": model, "prompt": prompt + "\\n/no_think", "stream": False,
               "think": False, "format": "json",
               "options": {{"num_ctx": NUM_CTX, "num_predict": NUM_PREDICT}}}}
    request = urllib.request.Request(
        OLLAMA + "/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={{"Content-Type": "application/json"}})
    # DGX'teki ortak Ollama geçici olarak 500 dönebiliyor (iş 42: "HTTP Error 500"); hemen pes etme
    for wait in (10, 20, None):
        try:
            with urllib.request.urlopen(request, timeout=900) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or wait is None:
                raise
            print(f"Ollama {{exc.code}} döndü, {{wait}} sn sonra yeniden denenecek", flush=True)
        except urllib.error.URLError:
            if wait is None:
                raise
            print(f"Ollama'ya ulaşılamadı, {{wait}} sn sonra yeniden denenecek", flush=True)
        time.sleep(wait)


print("CM6453 · plan analizi")
print("Model:", MODEL)
print("Gereksinim:", REQUIREMENT)
print("-" * 60, flush=True)

start = time.time()
try:
    result = ask(MODEL, PROMPT)
except urllib.error.URLError as exc:
    print("Ollama'ya ulaşılamadı:", exc)
    print("Adres job içinden erişilebilir olmalı:", OLLAMA)
    raise SystemExit(1)

def clean(result):
    text = result.get("response", "").strip()
    return text.split("</think>", 1)[1].strip() if "</think>" in text else text


def undefined(text):
    """İşlemlerde ya da kurallarda geçip "entities"te tanımlanmayan tablolar. İş 60 (kütüphane):
    model işlemleri ve kuralları dört tablo için yazdı ama entities'e yalnızca books'u koydu;
    Master tanımsız tabloları attı ve uygulama tek tablo çıktı."""
    def norm(x):
        return "_".join(str(x or "").lower().split())
    try:
        data = json.loads(text)
    except ValueError:
        return []
    defined = {{norm(e.get("name")) for e in data.get("entities") or [] if isinstance(e, dict)}}
    used = {{norm(o.get("entity")) for o in (data.get("operations") or []) + (data.get("rules") or [])
            if isinstance(o, dict)}}
    return sorted(u for u in used - defined if u)


answer = clean(result)
missing_first, retries = undefined(answer), 0
while undefined(answer) and retries < 2:
    missing = undefined(answer)
    retries += 1
    print(f"Eksik tablo tanımı: {{', '.join(missing)}} -> model cevabı baştan yazıyor ({{retries}}/2)", flush=True)
    again = (PROMPT + "\\n\\nYour previous answer:\\n" + answer + "\\n\\nIt is incomplete: " + ", ".join(missing)
             + " are used in 'operations' or 'rules' but are not defined in 'entities'. Reply again with "
             "the complete JSON: every table in 'entities' with all of its fields from the requirement.")
    try:
        result = ask(MODEL, again)
    except urllib.error.URLError as exc:
        print("Ollama'ya ulaşılamadı:", exc)
        break
    answer = clean(result)
seconds = time.time() - start
try:
    json.loads(answer)
    valid = True
except ValueError:
    valid = False
print(answer)
print("-" * 60)
print(f"Süre: {{seconds:.0f}} sn · okunan {{result.get('prompt_eval_count', 0)}} token · "
      f"yazılan {{result.get('eval_count', 0)}} token")

out = Path("/outputs")
try:
    (out / OUT_INFO).write_text(json.dumps({{
        "model": MODEL, "requirement": REQUIREMENT, "seconds": round(seconds, 1),
        "prompt_tokens": result.get("prompt_eval_count"), "output_tokens": result.get("eval_count"),
        "done_reason": result.get("done_reason"), "valid_json": valid,
        "missing_first": missing_first, "retries": retries, "missing": undefined(answer),
    }}, ensure_ascii=False, indent=1), encoding="utf-8")
    # sonuç en son yazılır: dosyanın görünmesi işin bittiğini gösterir (raif_client bunu bekler)
    (out / (OUT_JSON if valid else OUT_RAW)).write_text(answer, encoding="utf-8")
    if valid:
        print("Yazıldı: /outputs/" + OUT_JSON + " (geçerli JSON)")
    else:
        print("UYARI: cevap geçerli JSON değil -> /outputs/" + OUT_RAW + " "
              f"(bitme sebebi: {{result.get('done_reason')}})")
except OSError as exc:
    print("/outputs yazılamadı:", exc)
'''


def build(requirement: str, model: str, num_ctx: int, num_predict: int, out_stem: str = "analiz") -> str:
    """out_stem: çıktı dosyalarının adı (/outputs/<out_stem>.json); otomatik işler her plan için
    ayrı ad kullanır (raif_client), elle çalıştırmada analiz.json."""
    return TEMPLATE.format(stamp=datetime.now().strftime("%Y-%m-%d %H:%M"), ollama=OLLAMA_URL,
                           model=model, requirement=requirement, prompt=analysis_prompt(requirement),
                           num_ctx=num_ctx, num_predict=num_predict, out_json=out_stem + ".json",
                           out_raw=out_stem + "_ham.txt", out_info=out_stem + "_bilgi.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="RAIF DGX için plan analizi işi hazırlar")
    ap.add_argument("gereksinim", help="Uygulamanın gereksinimi (tam_deneme.py ile aynı metin)")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"RAIF'teki Ollama modeli (varsayılan: {DEFAULT_MODEL})")
    ap.add_argument("--ctx", type=int, default=16384, help="num_ctx")
    ap.add_argument("--cikti", type=int, default=8000, help="num_predict")
    ap.add_argument("--dosya", type=Path, default=OUT_FILE)
    args = ap.parse_args(argv)

    args.dosya.write_text(build(args.gereksinim, args.model, args.ctx, args.cikti), encoding="utf-8")
    print(f"Hazır: {args.dosya}")
    print(f"  model: {args.model} · {OLLAMA_URL}")
    print("\nSırasıyla:")
    print(f"  1. {args.dosya.name} dosyasını RAIF > Project Files > workspace altına yükle")
    print("  2. Jobs sayfasından çalıştır, bitince /outputs/analiz.json dosyasını indir")
    print(f"  3. python3 tam_deneme.py --parca --analiz analiz.json "
          f"--gereksinim {json.dumps(args.gereksinim, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
