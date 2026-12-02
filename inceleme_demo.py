"""
Kod incelemesi demosu (S4-04): Code Review Agent hatalı kodu bulur, kodu yazan ajan gerçek
modelle düzeltir, inceleme tekrar yapılır.

    python3 inceleme_demo.py                         # qwen2.5-coder:7b, en fazla 2 düzeltme turu
    python3 inceleme_demo.py --model qwen2.5-coder:7b --tur 2

Ne yapar (sistemdeki akışın aynısı, tek bilgisayarda ve panelsiz):
1. Başlangıç kodu: örnek kütüphane backend'i (worker-agents/frontend-agent/examples/library_app.py)
   + kitap arama özelliği. Bu kodda iki gerçek sorun var:
   - arama, kullanıcının yazdığını SQL'e f-string ile ekliyor (SQL injection)
   - POST / PUT handler'larında hata yönetimi yok (geçersiz JSON sunucuda hataya yol açar)
2. Review ajanı (worker-agents/review-agent/role.py) kodu inceler: ciddi sorunları kurallar bulur,
   model ek yorum yazar.
3. Ciddi sorun varsa yorumlar kodu yazan ajana gider: backend ajanının düzeltme yolu
   (worker-agents/backend-agent/role.py: önceki kod + sorunlar → "yalnız bunu düzelt") gerçek
   modelle çalışır; düzeltilen kod derlenir, sunucu başlatılır, endpoint'ler denenir.
4. Düzeltilen kod tekrar incelenir. Onaylanana ya da tur hakkı bitene kadar sürer.

Çıktılar projects/inceleme_demo/<zaman>/ klasörüne yazılır: her turun app.py'si, inceleme
raporları ve özet (ozet.md).
"""
import argparse
import difflib
import importlib.util
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for p in (ROOT, ROOT / "master-agent", ROOT / "worker-agents" / "common"):
    sys.path.insert(0, str(p))

from shared import config  # noqa: E402

SAMPLE_APP = ROOT / "worker-agents" / "frontend-agent" / "examples" / "library_app.py"
SAMPLE_SCHEMA = ROOT / "worker-agents" / "backend-agent" / "examples" / "library_schema.sql"
REQUIREMENT = ("Online kütüphane sistemi: kitap ekle, listele, başlığa göre ara; üye ekle, "
               "listele; kitap ödünç ver, iade al")
OUTPUT_FILE = "backend/app.py"

SEARCH_ENDPOINT = ('    {"method": "GET", "path": "/api/books/search", '
                   '"description": "Search books by title (?q=)"},\n')
SEARCH_HANDLER = '''    def do_GET(self):
        if self.path.startswith("/api/books/search"):
            q = self.path.split("q=", 1)[1] if "q=" in self.path else ""
            rows = db().execute(f"SELECT * FROM books WHERE title LIKE '%{q}%'").fetchall()
            return self.send_json(200, [dict(r) for r in rows])
'''


def say(msg: str = "") -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}" if msg else "", flush=True)


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def buggy_app() -> str:
    """Örnek backend + SQL injection içeren arama özelliği."""
    code = SAMPLE_APP.read_text(encoding="utf-8")
    code = code.replace('    {"method": "POST", "path": "/api/books", "description": "Create a book"},\n',
                        '    {"method": "POST", "path": "/api/books", "description": "Create a book"},\n'
                        + SEARCH_ENDPOINT, 1)
    code = code.replace("    def do_GET(self):\n", SEARCH_HANDLER, 1)
    assert "/api/books/search" in code and "LIKE '%{q}%'" in code, "örnek kod beklenen biçimde değil"
    return code


def show_findings(result: dict, limit_model: int = 3) -> None:
    rules = [f for f in result["findings"] if f["source"] == "kontrol"]
    model = [f for f in result["findings"] if f["source"] == "model"]
    for f in rules:
        mark = "❌ CİDDİ" if f["severity"] == "ciddi" else "⚠️  uyarı"
        say(f"   {mark}  satır {f['line'] or '-'}: {f['message']}")
        if f["severity"] == "ciddi" and f.get("snippet"):
            say(f"            → {f['snippet']}")
    if model:
        say(f"   Model yorumları (bilgi amaçlı, {len(model)} adet):")
        for f in model[:limit_model]:
            say(f"     · satır {f['line'] or '-'}: {f['message']}")
    if result.get("model_note"):
        say(f"   ({result['model_note']})")


def short_diff(before: str, after: str, limit: int = 40) -> list:
    lines = [l.rstrip("\n") for l in difflib.unified_diff(
        before.splitlines(True), after.splitlines(True), "önce", "sonra", n=0)]
    lines = [l for l in lines if not l.startswith(("---", "+++"))]
    return lines[:limit] + ([f"... ({len(lines) - limit} satır daha)"] if len(lines) > limit else [])


def search_line(code: str) -> str:
    for line in code.splitlines():
        if "books" in line and "LIKE" in line.upper():
            return line.strip()
    return "(arama sorgusu bulunamadı)"


def rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Code Review Agent demosu: hatalı kodu bulur, düzelttirir")
    ap.add_argument("--model", default="qwen2.5-coder:7b", help="Review ve backend ajanının modeli")
    ap.add_argument("--tur", type=int, default=config.REVIEW_MAX_ROUNDS,
                    help="Kodu yazan ajana en fazla kaç kez geri gönderilsin")
    ap.add_argument("--deneme", type=int, default=3,
                    help="Her düzeltme turunda backend ajanının en fazla deneme sayısı")
    ap.add_argument("--ollama", default=config.OLLAMA_HOST)
    ap.add_argument("--cikti", default=str(ROOT / "projects" / "inceleme_demo"),
                    help="Çıktıların yazılacağı klasör (altında zaman damgalı bir klasör açılır)")
    args = ap.parse_args(argv)

    from llm_client import OllamaClient
    review = load("review_role_demo", ROOT / "worker-agents" / "review-agent" / "role.py")
    backend = load("backend_role_demo", ROOT / "worker-agents" / "backend-agent" / "role.py")
    llm = OllamaClient(model=args.model, base_url=args.ollama, timeout=600,
                       think=getattr(config, "OLLAMA_THINK", None))
    if not llm.health_check():
        print(f"Ollama'ya ulaşılamadı ({args.ollama}). Ollama açık mı?", file=sys.stderr)
        return 1

    out = Path(args.cikti) / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    schema = SAMPLE_SCHEMA.read_text(encoding="utf-8")
    context = {"requirement": REQUIREMENT, "files": {"database/schema.sql": schema}}
    task = {"title": "Kütüphane API", "description": "Kitap, üye ve ödünç alma işlemleri için REST API"}

    code = buggy_app()
    first = code
    (out / "tur1_app.py").write_text(code, encoding="utf-8")
    rows = []
    say(f"Model: {args.model} · çıktı klasörü: {rel(out)}")
    say("1) Başlangıç kodu: kütüphane backend'i (backend ajanının yazdığı türden bir app.py)")
    say(f"   Arama sorgusu: {search_line(code)}")

    started_all = time.monotonic()
    for round_no in range(1, args.tur + 2):
        say("")
        say(f"── Tur {round_no}: Code Review Agent inceliyor ──")
        t0 = time.monotonic()
        result = review.run({"title": "Kod incelemesi"},
                            {"requirement": REQUIREMENT, "files": {OUTPUT_FILE: code},
                             "reviewed_category": "backend", "review_round": round_no}, llm)
        review_sec = time.monotonic() - t0
        report = result["files"].get("review/backend.md", "")
        (out / f"tur{round_no}_inceleme.md").write_text(report, encoding="utf-8")
        show_findings(result)
        verdict = "onaylandı ✅" if result["verdict"] == "approved" else "düzeltme istendi ❌"
        say(f"   Sonuç: {verdict} · {result['serious']} ciddi, {result['warnings']} uyarı "
            f"({review_sec:.0f} sn)")
        row = {"tur": round_no, "ciddi": result["serious"], "uyari": result["warnings"],
               "inceleme_sn": review_sec, "duzeltme_sn": None, "deneme": None}
        rows.append(row)
        if result["verdict"] == "approved":
            break
        if round_no > args.tur:
            say(f"   {args.tur} düzeltme turu bitti; sistemde görev sorunlarıyla kabul edilir "
                "ve sorunlar raporda kalır.")
            break

        say("")
        say(f"── Tur {round_no}: yorumlar backend ajanına gidiyor, model düzeltiyor ──")
        feedback = result["feedback"]
        for line in feedback.splitlines()[:6]:
            say(f"   │ {line[:150]}")
        t0 = time.monotonic()
        previous_error, fixed, attempts = feedback, None, 0
        for attempt in range(1, args.deneme + 1):
            attempts = attempt
            raw = backend._generate(llm, backend.build_prompt(task, context, previous_error, code))
            candidate = backend.browser_fixes(backend.extract_code(raw))
            check = backend.validate(candidate, context)
            if check.ok:
                fixed = candidate
                break
            (out / f"tur{round_no}_deneme{attempt}_reddedildi.py").write_text(candidate, encoding="utf-8")
            say(f"   {attempt}. deneme geri çevrildi (backend kontrolü): {check.reason[:140]}")
            previous_error = f"{feedback}\nAlso: {check.reason}"
        row["duzeltme_sn"], row["deneme"] = time.monotonic() - t0, attempts
        if fixed is None:
            say(f"   Backend ajanı {args.deneme} denemede çalışan bir düzeltme yazamadı; sistemde "
                "incelenen önceki sürüm kullanılır.")
            break
        say(f"   Düzeltildi: kod derlendi, sunucu başladı, endpoint'ler cevap verdi "
            f"({attempts}. denemede, {row['duzeltme_sn']:.0f} sn)")
        say(f"   Arama sorgusu artık: {search_line(fixed)}")
        code = fixed
        (out / f"tur{round_no + 1}_app.py").write_text(code, encoding="utf-8")

    total = time.monotonic() - started_all
    diff = short_diff(first, code)
    say("")
    say("── Özet ──")
    say("Tur | Ciddi | Uyarı | İnceleme | Düzeltme")
    for r in rows:
        fix = f"{r['duzeltme_sn']:.0f} sn ({r['deneme']}. deneme)" if r["duzeltme_sn"] else "-"
        say(f" {r['tur']}  |  {r['ciddi']}    |  {r['uyari']}    | {r['inceleme_sn']:.0f} sn    | {fix}")
    final = rows[-1]["ciddi"] == 0
    say(f"Son durum: {'ciddi sorun kalmadı ✅' if final else 'ciddi sorun kaldı ❌'} · toplam {total:.0f} sn")
    if diff:
        say("İlk ve son sürüm arasındaki değişiklik (ilk satırlar):")
        for line in diff[:24]:
            print("    " + line)

    summary = [f"# Kod incelemesi demosu", "", f"- Model: `{args.model}`",
               f"- Tarih: {datetime.now():%Y-%m-%d %H:%M}", f"- Toplam süre: {total:.0f} sn",
               f"- Son durum: {'ciddi sorun kalmadı' if final else 'ciddi sorun kaldı'}", "",
               "| Tur | Ciddi | Uyarı | İnceleme | Düzeltme |", "| --- | --- | --- | --- | --- |"]
    for r in rows:
        fix = f"{r['duzeltme_sn']:.0f} sn ({r['deneme']}. deneme)" if r["duzeltme_sn"] else "-"
        summary.append(f"| {r['tur']} | {r['ciddi']} | {r['uyari']} | {r['inceleme_sn']:.0f} sn | {fix} |")
    summary += ["", "## Değişiklik (ilk → son sürüm)", "", "```diff", *short_diff(first, code, 200), "```", ""]
    (out / "ozet.md").write_text("\n".join(summary), encoding="utf-8")
    say(f"Dosyalar: {rel(out)}/ (tur*_app.py, tur*_inceleme.md, ozet.md)")
    return 0 if final else 2


if __name__ == "__main__":
    sys.exit(main())
