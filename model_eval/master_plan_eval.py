"""
Sprint 5: Master modelini ölçer. Master'ın belge seti modelin tek bir kısa analizinden
(tablolar, alanlar, işlemler, iş kuralları) kodla yazılır; bu yüzden Master'ın kalitesi bu
analizin kalitesidir. Betik aynı 4 gereksinimi her modele analiz ettirir ve sonucu önceden
yazılmış doğru cevaplarla karşılaştırır. Frontend/backend çalışmaz: birkaç dakika sürer.

    python3 model_eval/master_plan_eval.py --model qwen3.5:4b --model qwen2.5-coder:7b
    python3 model_eval/master_plan_eval.py --model qwen3.5:4b --think     # düşünme modu açık

Puan (her gereksinim için, 0-100):
    tablolar   beklenen tabloların bulunanı (eş anlamlı adlar kabul)
    işlemler   beklenen işlemlerin bulunanı (tablo + işlem)
    fazlalık   sistemin ayıklamasından sonra kalan, gereksinimde olmayan işlem başına -10
               ('Fazla işlem' sütunu modelin ham cevabındaki uydurmayı gösterir)
    kural      gereksinimde bir iş kuralı varsa modelin onu yazması
    geçerli    cevap okunabilir JSON mu (değilse 0 puan)
Sonuç model_eval/results/master_plan_<zaman>.md dosyasına da yazılır.
"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "master-agent", ROOT / "worker-agents" / "common"):
    sys.path.insert(0, str(p))

import build_plan  # noqa: E402
from shared import config  # noqa: E402

CASES = [
    {"name": "not", "requirement": "Basit bir not uygulaması: not ekle, listele, sil",
     "entities": {"notes": ("notes", "note")},
     "ops": {("notes", "list"), ("notes", "create"), ("notes", "delete")},
     "rule": False},
    {"name": "yapılacaklar",
     "requirement": "Yapılacaklar listesi: görev ekle, tamamlandı olarak işaretle, sil",
     "entities": {"tasks": ("tasks", "todos", "todo_items", "items", "todo")},
     "ops": {("tasks", "list"), ("tasks", "create"), ("tasks", "update"), ("tasks", "delete")},
     "rule": False},
    {"name": "kütüphane",
     "requirement": "Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin, kütüphaneci "
                    "iadeleri takip etsin",
     "entities": {"books": ("books",), "loans": ("loans", "borrowings", "borrows", "checkouts", "rentals")},
     "ops": {("books", "list"), ("loans", "create"), ("loans", "update"), ("loans", "list")},
     "rule": True},
    {"name": "randevu",
     "requirement": "Kuaför randevu sistemi: müşteri randevu alabilsin, randevusunu iptal "
                    "edebilsin; aynı saate iki randevu verilmesin",
     "entities": {"appointments": ("appointments", "bookings", "reservations")},
     "ops": {("appointments", "list"), ("appointments", "create"), ("appointments", "delete")},
     "rule": True},
]


def score(case: dict, analysis, raw=None) -> dict:
    """analysis: sistemin kullandığı (ayıklanmış) analiz; raw: modelin ham cevabı (fazlalık
    sayısı ondan: modelin ne kadar uydurduğunu gösterir, sistem bunları zaten eler)."""
    if not analysis:
        return {"valid": False, "tables": 0, "ops": 0, "extra": 0, "rule": 0, "total": 0, "found": "-"}
    alias = {}
    for expected, names in case["entities"].items():
        for n in names:
            alias[n] = expected
    tables = {alias.get(e, e) for e in analysis["entities"]}
    t_score = len(tables & set(case["entities"])) / len(case["entities"])
    ops = {(alias.get(o["entity"], o["entity"]), o["action"]) for o in analysis["operations"]}
    o_score = len(ops & case["ops"]) / len(case["ops"])
    if raw:
        raw_tables = {alias.get(e, e) for e in raw["entities"]}
        raw_ops = {(alias.get(o["entity"], o["entity"]), o["action"]) for o in raw["operations"]}
        extra = len(raw_ops - case["ops"] - {(t, "list") for t in raw_tables})
    else:
        extra = len(ops - case["ops"] - {(t, "list") for t in tables})
    # puan: sistemin kullandığı analiz; uydurma ayrıca 'fazla işlem' sütununda görünür
    kept_extra = len(ops - case["ops"] - {(t, "list") for t in tables})
    rule = 1.0 if not case["rule"] else (1.0 if analysis.get("rules") else 0.0)
    total = max(0.0, 100 * (0.35 * t_score + 0.45 * o_score + 0.2 * rule) - 10 * kept_extra)
    found = "; ".join(f"{e}: {', '.join(sorted(o['action'] for o in analysis['operations'] if o['entity'] == e))}"
                      for e in analysis["entities"])
    if analysis.get("rules"):
        found += " · kural: " + " / ".join(r["rule"] for r in analysis["rules"])
    return {"valid": True, "tables": round(100 * t_score), "ops": round(100 * o_score), "extra": extra,
            "rule": round(100 * rule), "total": round(total), "found": found}


def run_model(model: str, think, url: str, cases=CASES, client=None) -> list:
    from llm_client import OllamaClient
    llm = client or OllamaClient(model=model, base_url=url, timeout=600, think=think)
    rows = []
    for case in cases:
        started = time.time()
        try:
            raw = llm.generate(build_plan.analysis_prompt(case["requirement"]), json_mode=True)
            raw_analysis = build_plan.parse_analysis(raw)                          # modelin dediği
            analysis = build_plan.parse_analysis(raw, case["requirement"])         # sistemin kullandığı
        except Exception as exc:  # noqa: BLE001
            raw_analysis = analysis = None
        seconds = time.time() - started
        row = {"model": model, "case": case["name"], "seconds": round(seconds, 1),
               **score(case, analysis, raw_analysis)}
        rows.append(row)
        print(f"  {case['name']:<13} {row['total']:>3} puan  {seconds:5.1f} sn  {row['found'][:110]}", flush=True)
    return rows


def report(rows: list) -> str:
    lines = ["# Master analiz ölçümü", "", f"Tarih: {datetime.now():%Y-%m-%d %H:%M}", "",
             "| Model | Ortalama puan | Ortalama süre | Geçerli JSON |", "|---|---|---|---|"]
    models = list(dict.fromkeys(r["model"] for r in rows))
    for m in models:
        mine = [r for r in rows if r["model"] == m]
        lines.append(f"| {m} | {sum(r['total'] for r in mine) / len(mine):.0f} | "
                     f"{sum(r['seconds'] for r in mine) / len(mine):.0f} sn | "
                     f"{sum(r['valid'] for r in mine)}/{len(mine)} |")
    lines += ["", "| Model | Gereksinim | Puan | Tablolar | İşlemler | Fazla işlem (ham) | Kural | Süre | Sistemin kullandığı |",
              "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"| {r['model']} | {r['case']} | {r['total']} | {r['tables']} | {r['ops']} | {r['extra']} | "
              f"{r['rule']} | {r['seconds']} sn | {r['found'].replace('|', '/')} |" for r in rows]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Master modelinin gereksinim analizini ölçer")
    ap.add_argument("--model", action="append", required=True, help="Ollama modeli (birden çok verilebilir)")
    ap.add_argument("--think", action="store_true", help="Düşünme modunu aç (qwen3.5 gibi modeller)")
    ap.add_argument("--ollama", default=config.OLLAMA_HOST)
    args = ap.parse_args(argv)
    rows = []
    for model in args.model:
        print(f"{model}{' (düşünme açık)' if args.think else ''}:", flush=True)
        rows += run_model(model, True if args.think else getattr(config, "OLLAMA_THINK", None), args.ollama)
    text = report(rows)
    out = ROOT / "model_eval" / "results" / f"master_plan_{datetime.now():%Y%m%d-%H%M%S}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print("\n" + text)
    print(f"Sonuç: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
