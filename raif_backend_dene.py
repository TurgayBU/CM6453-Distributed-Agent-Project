"""RAIF DGX'e yalnızca backend yazdırıp ne kadar iyi olduğunu ölçer (Sprint 5).

Bilgisayarda hiçbir model çalışmaz:
1. plan RAIF'te (analiz) çıkarılır, kodla kurulur
2. backend RAIF'te GPU işi olarak yazılır (raif_task_job: parça parça, canlı deneme,
   sözleşme testleri DGX'te)
3. sonuç burada model kullanmadan ölçülür: sözleşme testleri kodla üretilip backend'e karşı
   çalıştırılır
4. rapor: projects/raif_deneme/<zaman>/rapor.md (+ app.py, schema.sql, plan.md)

    python3 raif_backend_dene.py "Gym app: add, list and delete members; ..."
    python3 raif_backend_dene.py --model qwen3:8b "..."

Gerekli: shared/raif_local.json (raif_local.example.json'a bakın).
"""
import argparse
import importlib.util
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT_ROOT = ROOT / "projects" / "raif_deneme"
for p in (ROOT, ROOT / "master-agent", ROOT / "worker-agents" / "common"):
    sys.path.insert(0, str(p))

import build_plan  # noqa: E402
import raif_client  # noqa: E402
import raif_task_job  # noqa: E402

DEFAULT_REQ = ("Gym app: add, list and delete members; add, list and update classes; "
               "enroll a member in a class and cancel an enrollment.")


class NoLocalModel:
    """Bilgisayarda model çalışmasın: planın gözden geçirme sorusuna 'eksik yok' der,
    testing ajanına boş cevap verir (testler kodla üretilir)."""
    model = "yok (yerel model kullanılmadı)"

    def generate(self, prompt, json_mode=True, max_tokens=None):
        return '{"missing": []}' if json_mode else "```python\n```"


def load_role(category):
    path = ROOT / "worker-agents" / f"{category}-agent" / "role.py"
    spec = importlib.util.spec_from_file_location(f"{category}_role_dene", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="RAIF DGX'e backend yazdırıp ölçer")
    ap.add_argument("gereksinim", nargs="?", default=DEFAULT_REQ)
    ap.add_argument("--model", help="DGX modeli (varsayılan: raif_local.json'daki)")
    ap.add_argument("--sure", type=float, default=20, help="backend işinin süre sınırı (dk)")
    args = ap.parse_args(argv)

    conf = raif_client.settings()
    if not conf:
        print("shared/raif_local.json yok ya da eksik (örnek: shared/raif_local.example.json)")
        return 1
    if args.model:
        conf = {**conf, "model": args.model}
    out_dir = OUT_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # 1. plan (analiz DGX'te)
    print(f"Gereksinim: {args.gereksinim}\n\n1/3 Plan (RAIF DGX)")
    plan = build_plan.make_plan(NoLocalModel(), args.gereksinim, on_step=lambda m: print("   ", m))
    if (plan.get("planner") or {}).get("where") != "raif":
        print("Plan DGX'te yapılamadı:", (plan.get("planner") or {}).get("raif_error"))
        return 1
    plan_s = time.time() - t0
    contract = plan["contract"]
    schema = contract["schema_sql"]
    (out_dir / "plan.md").write_text(build_plan.plan_markdown(plan), encoding="utf-8")
    (out_dir / "schema.sql").write_text(schema, encoding="utf-8")
    tables = [e["name"] for e in contract["entities"]]
    print(f"    {len(tables)} tablo: {', '.join(tables)} · {len(contract['parts'])} parça · "
          f"{len(contract['endpoints'])} endpoint · {plan_s:.0f} sn")

    # 2. backend (DGX'te)
    print(f"\n2/3 Backend (RAIF DGX, {conf['model']})")
    task = {"task_id": "raif-deneme-backend", "category": "backend", "title": "Backend",
            "description": args.gereksinim, "weights": {"coding": 1}}
    context = {"requirement": args.gereksinim, "build_mode": "parca", "plan": plan, "llm": "ollama",
               "files": {"database/schema.sql": schema}}
    stem = f"cm_task_backend_deneme_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:4]}"
    code = raif_task_job.build("backend", task, context, conf["model"], stem, num_ctx=int(conf["num_ctx"]))
    info = {}
    t1 = time.time()
    raw = raif_client.run_job(conf, code, stem, lambda m: print("   ", m), what="backend sonucu",
                              timeout_min=args.sure, info=info, extra_outputs=())
    be_s = time.time() - t1
    if raw is None:
        print("Backend DGX'ten alınamadı:", info.get("error"))
        return 1
    out = json.loads(raw)
    app = (out.get("files") or {}).get("backend/app.py", "")
    if app:
        (out_dir / "app.py").write_text(app, encoding="utf-8")
    if out.get("raif_error"):
        print(out["raif_error"])

    # 3. ölçüm (burada, modelsiz)
    print("\n3/3 Sözleşme testleri (bu bilgisayarda, model kullanmadan)")
    tests = {}
    if app:
        testing = load_role("testing")
        ctx = {"requirement": args.gereksinim, "build_mode": "parca", "plan": plan,
               "files": {"database/schema.sql": schema, "backend/app.py": app}}
        tests = testing.run({"title": "Tests"}, ctx, NoLocalModel())
        test_file = (tests.get("files") or {}).get("testing/test_app.py")
        if test_file:
            (out_dir / "test_app.py").write_text(test_file, encoding="utf-8")
    run_n, passed = tests.get("tests_run") or 0, tests.get("passed") or 0
    print(f"    {passed}/{run_n} test geçti")

    # rapor
    usage = out.get("llm_usage") or {}
    parts = out.get("parts") or []
    lines = [f"# RAIF DGX backend denemesi · {out_dir.name}", "",
             f"- Gereksinim: {args.gereksinim}",
             f"- Model: `{conf['model']}` (plan ve backend DGX'te; bu bilgisayarda model çalışmadı)",
             f"- Sonuç: **{out.get('status')}** · {out.get('summary', '')}",
             f"- Testler: **{passed}/{run_n}**" + (f" · geçmeyen: {', '.join(tests.get('failing_tests') or [])}"
                                                    if tests.get("failing_tests") else ""),
             f"- Süre: plan {plan_s:.0f} sn · backend işi {be_s:.0f} sn (DGX'te çalışma "
             f"{(out.get('raif') or {}).get('seconds', '?')} sn) · toplam {time.time() - t0:.0f} sn",
             f"- Model: {usage.get('calls', '?')} çağrı · {usage.get('output_tokens', '?')} token yazıldı · "
             f"{usage.get('tokens_per_second', '?')} tok/sn · sınırda kesilen cevap: "
             f"{usage.get('cut_off', '?')} · DGX işi {info.get('job')}",
             "", "## Parçalar", "", "| # | Parça | Durum | Deneme | Satır |", "|---|---|---|---|---|"]
    lines += [f"| {p.get('no')} | {p.get('name')} | {p.get('status')} | {p.get('attempts', '')} | "
              f"{p.get('lines', '')} |" for p in parts]
    if out.get("attempt_errors"):
        lines += ["", "## Geri çevrilen denemeler", ""] + [f"- {e}" for e in out["attempt_errors"]]
    calls = usage.get("per_call") or []
    if calls:
        lines += ["", "## Model çağrıları", "", "| # | Token | Bitiş | Cevabın başı |", "|---|---|---|---|"]
        lines += [f"| {i} | {c.get('tokens')} | {c.get('done')} | "
                  f"`{' '.join(str(c.get('head') or '').split())[:90].replace('|', '/').replace('`', '')}` |"
                  for i, c in enumerate(calls, 1)]
    if out.get("known_issues"):
        lines += ["", "## Kalan sorunlar", ""] + [f"- {e}" for e in out["known_issues"]]
    report = "\n".join(lines) + "\n"
    (out_dir / "rapor.md").write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"Klasör: {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
