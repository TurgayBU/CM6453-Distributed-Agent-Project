"""
Tam deneme: ekip modunun bütün yapımını tek bilgisayarda, gerçek modellerle çalıştırır.

    python3 tam_deneme.py                      # 3 ekip arkadaşı, yüklü modellerden farklı olanlar
    python3 tam_deneme.py --kisi 2 --model qwen2.5-coder:7b
    python3 tam_deneme.py --gereksinim "Basit bir not uygulaması: not ekle, listele, sil"
    python3 tam_deneme.py --parca              # parça parça yapım (Sprint 5): önce plan.md

Ne yapar:
1. Ayrı bir veritabanı ve klasörle (projects/tam_deneme/<zaman>/) paneli ekip modunda açar
   (port 8010; açık panelinize dokunmaz). İzlemek için: http://127.0.0.1:8010
2. Bu bilgisayarda N "ekip arkadaşı" başlatır ("Ekibe katıl → Aktif et" ile aynı kod);
   her biri bu bilgisayarın Ollama'sını kullanır.
3. Gereksinimi Ollama ile çalıştırır, adımları süreleriyle yazar.
4. Bitince üretilen backend'i gerçekten çalıştırıp endpoint'lerini dener, testleri yeniden
   çalıştırır ve bir rapor yazar (rapor.md). Rapor yolunu Claude'a gönderin.
"""
import argparse
import contextlib
import io
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
for p in (ROOT, ROOT / "master-agent", ROOT / "requirements-service", DB_DIR,
          ROOT / "worker-agents" / "common"):
    sys.path.insert(0, str(p))

from shared import config  # noqa: E402

DEFAULT_REQUIREMENT = ("Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin, "
                       "kütüphaneci iadeleri takip etsin")
PREFERRED = ("qwen2.5-coder:7b", "gemma3:4b", "qwen3.5:4b", "qwen2.5:7b", "llama3.2:3b")
NAMES = ["deneme-esra", "deneme-merve", "deneme-okan", "deneme-melisa", "deneme-ilayda"]


def say(msg: str = "") -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}" if msg else "", flush=True)


def fmt(sec) -> str:
    if sec is None:
        return "-"
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def prepare_db(db_path: Path) -> None:
    from seed_agents import seed_agents
    import import_model_scores
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
    import_model_scores.DATABASE_PATH = db_path
    with contextlib.redirect_stdout(io.StringIO()):
        import_model_scores.import_scores()


def pick_models(installed: list, wanted: list, count: int) -> list:
    if wanted:
        missing = [m for m in wanted if m not in installed]
        if missing:
            sys.exit(f"Bu modeller yüklü değil: {', '.join(missing)} (ollama pull ...)")
        pool = wanted
    else:
        pool = [m for m in PREFERRED if m in installed] or installed
    return [pool[i % len(pool)] for i in range(count)]


def live_check(project: Path) -> list:
    """Üretilen backend'i backend ajanının smoke testiyle gerçekten çalıştırır."""
    import importlib.util
    app = project / "backend" / "app.py"
    if not app.is_file():
        return ["backend/app.py yok (backend adımı başarılı bitmedi)"]
    spec = importlib.util.spec_from_file_location(
        "backend_role_check", ROOT / "worker-agents" / "backend-agent" / "role.py")
    role = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(role)
    code = app.read_text(encoding="utf-8")
    endpoints = role.parse_endpoints(code) or []
    lines = [f"{len(endpoints)} endpoint: " + ", ".join(f"{e.get('method')} {e.get('path')}"
                                                       for e in endpoints[:12])]
    error = role.smoke_test(code, endpoints)
    lines.append("canlı deneme: ✅ sorun yok (listeler, olmayan id → 404, eksik alan → 400)"
                 if error is None else f"canlı deneme: ❌ {error}")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ekip modunu tek bilgisayarda gerçek modellerle dener")
    ap.add_argument("--kisi", type=int, default=3, help="Ekip arkadaşı sayısı (1-5)")
    ap.add_argument("--model", action="append", help="Kullanılacak model (birden çok verilebilir)")
    ap.add_argument("--gereksinim", default=DEFAULT_REQUIREMENT)
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--sure", type=int, default=75, help="En fazla kaç dakika beklensin")
    ap.add_argument("--master", help="Planı yapan Master modeli (varsayılan: shared/config.py MASTER_MODEL)")
    ap.add_argument("--analiz", help="Başka bir bilgisayarda hazırlanmış analiz cevabı (raif_hazirla.py)")
    ap.add_argument("--master-url", help="Master'ın Ollama adresi (ör. DGX tüneli: http://localhost:11500)")
    ap.add_argument("--raif-yok", action="store_true",
                    help="shared/raif_local.json olsa da planı RAIF DGX'e yaptırma")
    ap.add_argument("--parca", action="store_true",
                    help="Parça parça yapım: Master önce plan.md hazırlar, ajanlar dosyalarını "
                         "parça parça büyütür (varsayılan: tek seferde)")
    args = ap.parse_args(argv)

    import pool_worker
    ollama_url, installed = pool_worker.find_ollama()
    if not installed:
        say(f"Ollama'ya ulaşılamadı ya da hiç model yok ({ollama_url}). Ollama'yı açın.")
        return 1
    if args.master:   # planı yapan model (kod modeli --model ile ayrı seçilir)
        if args.master not in installed:
            say(f"{args.master} yüklü değil: ollama pull {args.master}")
            return 1
        config.MASTER_MODEL = args.master
    if args.master_url:   # plan başka bir bilgisayardaki modelle yapılır (ör. DGX, SSH tüneli)
        os.environ["OLLAMA_MASTER_HOST"] = args.master_url
        config.MASTER_OLLAMA_HOST = config._ollama_url(args.master_url)
    if args.analiz:   # plan RAIF DGX gibi başka bir bilgisayarda üretildi
        hazir = Path(args.analiz).resolve()
        if not hazir.is_file():
            say(f"Analiz dosyası yok: {hazir}")
            return 1
        os.environ["CM_ANALYSIS_FILE"] = str(hazir)
    if args.raif_yok:
        os.environ["CM_RAIF"] = "0"
    try:
        import raif_client
        plan_on = "" if args.analiz else raif_client.label()
    except ImportError:
        plan_on = ""
    if plan_on:
        say(f"Plan analizi: {plan_on} (shared/raif_local.json; kapatmak için --raif-yok)")
    count = max(1, min(args.kisi, len(NAMES)))
    models = pick_models(installed, args.model or [], count)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work = ROOT / "projects" / "tam_deneme" / stamp
    work.mkdir(parents=True, exist_ok=True)
    db_path = work / "agents.db"
    prepare_db(db_path)

    import control_center
    import server as panel
    from progress import requirement_progress

    url = f"http://127.0.0.1:{args.port}"
    center = control_center.ControlCenter(db_path, master_url=url, network="local",
                                          projects_dir=work / "projects")
    try:
        srv = panel.make_server("127.0.0.1", args.port, db_path=db_path, control=center)
    except OSError as exc:
        say(f"Port {args.port} kullanımda ({exc}). --port ile başka bir port verin.")
        return 1
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    center.set_network("team")
    center.start_polling()
    say(f"Panel ekip modunda: {url}  (tarayıcıdan izleyebilirsiniz)")
    say(f"Ollama: {ollama_url}  yüklü modeller: {', '.join(installed)}")

    workers = []
    for name, model in zip(NAMES, models):
        w = pool_worker.PoolWorker(url, name, model, ollama_url=ollama_url)
        w.start()
        workers.append(w)
        say(f"Ekip arkadaşı: {name:14} {model}")
    deadline = time.time() + 30
    while center.pool.snapshot()["active"] < count and time.time() < deadline:
        time.sleep(0.5)

    report = [f"# Tam deneme {stamp}", "", f"- Gereksinim: {args.gereksinim}",
              f"- Ekip: " + ", ".join(f"{w.name} ({w.model})" for w in workers),
              f"- Master modeli: {config.MASTER_MODEL}"
              + (f" · plan analizi: {plan_on}" if plan_on else f" · plan analizi: dosyadan ({Path(args.analiz).name})" if args.analiz else ""),
              f"- Yapım biçimi: {'parça parça' if args.parca else 'tek seferde'}", ""]
    started = time.time()
    try:
        say(f"Gereksinim çalıştırılıyor (Ollama): {args.gereksinim}")
        say(f"Master ({config.MASTER_MODEL}) görevleri bölüyor" + (" ve planı hazırlıyor" if args.parca else "")
            + "; 1-2 dakika sürebilir")
        # Master'ın adımlarını (Plan 1/4 analiz, 2/4 parçalar ...) çalışırken terminale yaz
        watching = threading.Event()

        def watch_master():
            last = max([e["id"] for e in center.events.since(0)] or [0])
            while not watching.wait(1):
                for e in center.events.since(last):
                    last = max(last, e["id"])
                    if e["kind"] == "run" and (e["message"].startswith("Plan") or "bölündü" in e["message"]):
                        say("  Master: " + e["message"][:200])
        threading.Thread(target=watch_master, daemon=True).start()
        try:
            info = center.run(args.gereksinim, "ollama", "parca" if args.parca else "tek")
        finally:
            watching.set()
        req_id = info["requirement_id"]
        say(f"Master {len(info['routes'])} adıma böldü ({info['duration_ms'] / 1000:.0f} sn)")
        report.append(f"- Görev bölme: {len(info['routes'])} adım, {info['duration_ms'] / 1000:.0f} sn"
                      + (" (plan dahil)" if info.get("plan_parts") else ""))
        if info.get("plan_parts"):
            report.append(f"- Plan: {len(info['plan_parts'])} parça — " + ", ".join(info["plan_parts"]))
            say("Plan: " + ", ".join(info["plan_parts"]))
        elif args.parca:
            report.append("- Plan çıkarılamadı: tek seferde yapıldı")

        last = {}
        progress = None
        while time.time() - started < args.sure * 60:
            with sqlite3.connect(db_path) as conn:
                progress = requirement_progress(conn, req_id)
            for s in progress["steps"]:
                review = (s.get("review") or {}).get("status") or ""
                key = (s["status"], s.get("agent"), s.get("attempts"), review)
                if last.get(s["task_id"]) != key:
                    last[s["task_id"]] = key
                    extra = f" · inceleme: {review}" if review else ""
                    err = f" · {s['error'][:140]}" if s.get("error") and s["status"] == "failed" else ""
                    say(f"{s['label']:<12} {s['status']:<11} {s.get('agent') or '':<20} "
                        f"{fmt(s.get('elapsed_seconds'))}{extra}{err}")
            if progress["finished"]:
                break
            time.sleep(5)
        total = time.time() - started
        say(f"Yapım {'bitti' if progress and progress['finished'] else 'süre doldu'}: {fmt(total)}")

        report += ["", f"## Sonuç: {progress['state'] if progress else '?'} · toplam {fmt(total)}", "",
                   "| Adım | Durum | Bilgisayar | Model | Deneme | Süre | İnceleme | Not |",
                   "|---|---|---|---|---|---|---|---|"]
        for s in (progress or {}).get("steps", []):
            r = s.get("review") or {}
            note = (s.get("error") or s.get("summary") or "").replace("|", "/").replace("\n", " ")[:160]
            report.append(f"| {s['label']} | {s['status']} | {s.get('agent') or ''} | {s.get('model') or ''} "
                          f"| {s.get('attempts') or ''} | {fmt(s.get('elapsed_seconds'))} "
                          f"| {r.get('status') or ''} {('tur ' + str(r['round'])) if r.get('round') else ''} | {note} |")

        # Geri çevrilen denemelerin sebepleri (backend): neden birden fazla deneme sürdü
        with sqlite3.connect(db_path) as conn:
            try:
                rows = conn.execute(
                    """SELECT t.category, r.details FROM task_results r JOIN tasks t ON t.id = r.task_id
                       WHERE t.requirement_id = ? ORDER BY r.id""", (req_id,)).fetchall()
            except sqlite3.Error:
                rows = []
        lines, usage = [], {}
        for category, details in rows:
            try:
                data = json.loads(details or "{}") or {}
            except ValueError:
                data = {}
            lines += [f"- {category}: {e[:300]}" for e in data.get("attempt_errors") or []]
            u = data.get("llm_usage") or {}
            if u.get("calls"):
                acc = usage.setdefault(category, {k: 0 for k in u if k != "tokens_per_second"})
                for k in acc:
                    acc[k] += u.get(k) or 0
        if lines:
            report += ["", "## Geri çevrilen denemeler", ""] + lines
        # Sürenin nereye gittiği (Ollama'nın kendi ölçümü): prompt okuma ve cevap yazma ayrı
        master_u = info.get("master_usage") or {}
        if master_u.get("calls"):
            usage = {"master": {k: v for k, v in master_u.items() if k != "tokens_per_second"}, **usage}
        if usage:
            report += ["", "## Model kullanımı (Ollama ölçümü)", "",
                       "| Adım | Çağrı | Prompt token | Okuma sn | Çıktı token | Yazma sn | Yazma hızı | Toplam sn |",
                       "|---|---|---|---|---|---|---|---|"]
            for category, u in usage.items():
                speed = f"{u['output_tokens'] / u['output_seconds']:.1f} tok/sn" if u.get("output_seconds") else "-"
                report.append(f"| {category} | {u['calls']} | {u['prompt_tokens']} | {u['prompt_seconds']:.0f} | "
                              f"{u['output_tokens']} | {u['output_seconds']:.0f} | {speed} | {u['seconds']:.0f} |")
            say("Model kullanımı: " + ", ".join(f"{c} {u['calls']} çağrı / {u['output_tokens']} token / "
                                                  f"{u['seconds']:.0f} sn" for c, u in usage.items()))

        project = work / "projects" / str(req_id)
        report += ["", "## Üretilen proje", f"- Klasör: {project}"]
        try:
            check = live_check(project)
        except Exception as exc:  # noqa: BLE001
            check = [f"canlı deneme yapılamadı: {exc}"]
        report += [f"- {line}" for line in check]
        for line in check:
            say(line)
        testing = next((s for s in (progress or {}).get("steps", []) if s["category"] == "testing"), None)
        if testing and testing["status"] == "done":
            try:
                rerun = center.rerun_tests(testing["task_id"])
                failing = rerun["details"].get("failing_tests") or []
                line = f"üretilen testler: {rerun['summary']}" + (f" · geçmeyen: {', '.join(failing[:6])}" if failing else "")
            except Exception as exc:  # noqa: BLE001
                line = f"testler çalıştırılamadı: {exc}"
            report.append(f"- {line}")
            say(line)
        plan_md = project / "plan.md"
        if plan_md.is_file():
            report += ["", "## Plan (plan.md)", "", *plan_md.read_text(encoding="utf-8").splitlines()[2:60]]
        integ = project / "integration" / "report.md"
        if integ.is_file():
            report += ["", "## Integration raporu (ilk satırlar)", "", *integ.read_text(encoding="utf-8").splitlines()[:25]]
        snap = center.pool.snapshot()
        report += ["", "## Ekip", ""] + [
            f"- {m['name']} ({m['model']}): {m['done']} bitti, {m['failed']} hata, ort. {fmt(m.get('avg_seconds'))}"
            for m in snap["members"]]
        events = [e for e in center.events.since(0) if e["kind"] in ("error", "review", "result")]
        report += ["", "## Olaylar (son 40)", ""] + [f"- {e['message'][:220]}" for e in events[-40:]]
    except KeyboardInterrupt:
        say("Durduruldu (Ctrl+C).")
        report.append("\nKullanıcı durdurdu.")
    except Exception as exc:  # noqa: BLE001
        say(f"Hata: {exc}")
        report.append(f"\nHata: {exc}")
    finally:
        for w in workers:
            w.stop()
        srv.shutdown()
        srv.server_close()
        center.shutdown()
        out = work / "rapor.md"
        out.write_text("\n".join(report) + "\n", encoding="utf-8")
        say("")
        say(f"Rapor: {out}")
        say("Bu yolu ve son satırları Claude'a gönderin; veritabanı da aynı klasörde (agents.db).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
