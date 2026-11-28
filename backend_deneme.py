"""
Yalnızca Master + database + backend: backend'in iki yazım biçimini aynı plan üzerinde
gerçek modelle karşılaştırır (frontend, testler, inceleme ve panel çalışmaz; birkaç dakika).

    python3 backend_deneme.py                                  # not uygulaması, iki biçim
    python3 backend_deneme.py --stil fonksiyon                 # yalnızca yeni biçim
    python3 backend_deneme.py --gereksinim "Yapılacaklar listesi: görev ekle, tamamlandı işaretle, sil"

Biçimler:
    fonksiyon  iskeleti kod yazar, model her parçada yalnızca o parçanın fonksiyonlarını yazar
    dosya      model her parçada bütün app.py'yi yeniden yazar (önceki parça parça yöntem)

Her biçim için: süre, model çağrısı, okunan/yazılan token (Ollama'nın ölçümü), parça
sonuçları ve üretilen backend'in gerçekten çalıştırılıp denenmesi (listeler, 404, 400,
CORS ön kontrolü, eklenen kayıt listede mi, silinen kalktı mı). Sonuç:
projects/backend_deneme/<zaman>/rapor.md (+ her biçimin app.py'si).
"""
import argparse
import importlib.util
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for p in (ROOT, ROOT / "master-agent", ROOT / "worker-agents" / "common"):
    sys.path.insert(0, str(p))

from shared import config  # noqa: E402

DEFAULT_REQUIREMENT = "Basit bir not uygulaması: not ekle, listele, sil"
OUT_DIR = ROOT / "projects" / "backend_deneme"


def say(msg: str = "") -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}" if msg else "", flush=True)


def load_role(category: str):
    spec = importlib.util.spec_from_file_location(f"{category}_role_deneme",
                                                  ROOT / "worker-agents" / f"{category}-agent" / "role.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def client(model: str, url: str):
    from llm_client import OllamaClient
    return OllamaClient(model=model, base_url=url, timeout=600,
                        think=getattr(config, "OLLAMA_THINK", None))


def usage_line(u: dict) -> str:
    speed = f"{u['tokens_per_second']} tok/sn" if u.get("tokens_per_second") else "-"
    return (f"{u['calls']} çağrı · okunan {u['prompt_tokens']} token ({u['prompt_seconds']:.0f} sn) · "
            f"yazılan {u['output_tokens']} token ({u['output_seconds']:.0f} sn, {speed})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Master + database + backend; backend yazım biçimlerini karşılaştırır")
    ap.add_argument("--model", default="qwen2.5-coder:7b", help="Kodu yazan model")
    ap.add_argument("--gereksinim", default=DEFAULT_REQUIREMENT)
    ap.add_argument("--stil", choices=("fonksiyon", "dosya", "ikisi"), default="ikisi")
    args = ap.parse_args(argv)

    import pool_worker
    url, installed = pool_worker.find_ollama()
    if not installed:
        say(f"Ollama'ya ulaşılamadı ya da hiç model yok ({url}).")
        return 1
    for m in (config.MASTER_MODEL, args.model):
        if m not in installed:
            say(f"{m} yüklü değil (ollama pull {m}).")
            return 1
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = OUT_DIR / stamp
    out.mkdir(parents=True, exist_ok=True)
    report = [f"# Backend denemesi {stamp}", "", f"- Gereksinim: {args.gereksinim}",
              f"- Master: {config.MASTER_MODEL} · kod: {args.model} · bağlam: {config.OLLAMA_NUM_CTX} token", ""]

    # 1. Master: plan ve belgeler
    import build_plan
    master = client(config.MASTER_MODEL, url)
    say(f"Master ({config.MASTER_MODEL}) planı hazırlıyor...")
    t0 = time.time()
    plan = build_plan.make_plan(master, args.gereksinim, on_step=lambda m: say("  " + m))
    if not plan.get("contract"):
        say("Master analiz çıkaramadı (belge seti yok); fonksiyon biçimi denenemez.")
        return 1
    for name, text in plan["spec"].items():
        (out / "docs").mkdir(exist_ok=True)
        (out / "docs" / name).write_text(text, encoding="utf-8")
    report += [f"## Master: {time.time() - t0:.0f} sn", f"- {usage_line(master.usage())}",
               "- Parçalar: " + ", ".join(p["name"] for p in plan["parts"]), ""]

    # 2. Database
    say(f"Database ({args.model})...")
    database = load_role("database")
    db_llm = client(args.model, url)
    ctx = {"requirement": args.gereksinim, "llm": "ollama", "build_mode": "parca", "plan": plan, "files": {}}
    t0 = time.time()
    db_out = database.run({"title": "Database schema", "description": args.gereksinim}, ctx, db_llm) \
        if callable(getattr(database, "run", None)) else None
    if db_out is None:
        sys.path.insert(0, str(ROOT / "worker-agents" / "common"))
        from task_runner import run_role
        db_out = run_role(database, {"title": "Database schema", "description": args.gereksinim}, ctx, db_llm)
    schema = (db_out.get("files") or {}).get("database/schema.sql") or plan["contract"]["schema_sql"]
    report += [f"## Database: {db_out.get('status')} · {time.time() - t0:.0f} sn",
               f"- {usage_line(db_llm.usage())}", ""]
    say(f"Database {db_out.get('status')} ({time.time() - t0:.0f} sn)")

    # 3. Backend, istenen biçim(ler)le
    backend = load_role("backend")
    styles = ("fonksiyon", "dosya") if args.stil == "ikisi" else (args.stil,)
    rows = []
    for style in styles:
        say(f"Backend, {style} biçimi ({args.model})...")
        llm = client(args.model, url)
        bctx = {**ctx, "files": {"database/schema.sql": schema}, "backend_style": style}
        t0 = time.time()
        result = backend.run({"title": "REST API", "description": args.gereksinim}, bctx, llm,
                             on_attempt=lambda n, why: say(f"  geri çevrildi: {why[:160]}"))
        seconds = time.time() - t0
        code = (result.get("files") or {}).get("backend/app.py", "")
        (out / f"app_{style}.py").write_text(code, encoding="utf-8")
        check = backend.smoke_test(code, backend.parse_endpoints(code) or []) if code else "kod yok"
        u = llm.usage()
        parts = result.get("parts") or []
        rows.append({"style": style, "status": result.get("status"), "seconds": seconds, "usage": u,
                     "parts": parts, "check": check, "lines": len(code.splitlines()),
                     "errors": result.get("attempt_errors") or []})
        say(f"Backend {style}: {result.get('status')} · {seconds:.0f} sn · {usage_line(u)} · "
            f"canlı deneme: {'✅' if check is None else '❌ ' + str(check)[:120]}")

    report += ["## Backend karşılaştırması", "",
               "| Biçim | Sonuç | Süre | Çağrı | Okunan token | Yazılan token | Yazma hızı | Parçalar | Dosya | Canlı deneme |",
               "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        u = r["usage"]
        done = sum(1 for p in r["parts"] if p.get("status") == "tamam")
        report.append(f"| {r['style']} | {r['status']} | {r['seconds']:.0f} sn | {u['calls']} | {u['prompt_tokens']} | "
                      f"{u['output_tokens']} | {u.get('tokens_per_second') or '-'} tok/sn | {done}/{len(r['parts'])} | "
                      f"{r['lines']} satır | {'✅' if r['check'] is None else '❌ ' + str(r['check'])[:100]} |")
    for r in rows:
        if r["errors"]:
            report += ["", f"### Geri çevrilen denemeler ({r['style']})", ""] + [f"- {e[:300]}" for e in r["errors"]]
    (out / "rapor.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    (out / "sonuc.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    say("")
    say(f"Rapor: {out / 'rapor.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
