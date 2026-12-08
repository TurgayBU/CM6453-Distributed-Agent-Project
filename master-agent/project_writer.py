"""
S4-01: Ajanların ürettiği dosyaları tek bir çalıştırılabilir proje klasöründe toplar.

Her TASK_RESULT geldiğinde (ControlCenter) o gereksinimin klasörü güncellenir:

    projects/<requirement_id>/
        README.md            gereksinim, adımlar (ajan, model, durum), nasıl çalıştırılır
        run.py               backend'i başlatır, arayüzü tarayıcıda açar
        database/schema.sql
        backend/app.py
        frontend/index.html
        testing/test_app.py
        integration/report.md    S4-02: dosyalar birbirine uyuyor mu (uyumsuzluk varsa da yazılır)
        review/<adım>.md         S4-04: kod incelemesi raporları (güvenlik, hata yönetimi)
        plan.md                  Sprint 5: parça parça yapımda Master'ın planı

    collect_files(conn, requirement_id) -> {"yol": "içerik"}   (veritabanındaki son sonuçlardan)
    write_project(conn, requirement_id, root) -> dict | None    (dosya yoksa None)
    project_zip(root, requirement_id) -> bytes | None

Ajanın verdiği yollar güvenilmez kabul edilir: mutlak yol, ".." ya da klasör dışına
çıkan yol yazılmaz.
"""
import io
import json
import zipfile
from pathlib import Path, PurePosixPath
from typing import Optional

from build_plan import load_plan, plan_markdown
from code_review import review_reports
from progress import PIPELINE, requirement_progress

GENERATED_NAMES = ("README.md", "run.py")
# Başarısız görevin dosyaları projeye yazılmaz (çalışmayan kod), ama integration görevinin
# "başarısız" sonucu uyumsuzluk bulduğu anlamına gelir; raporu tam da o zaman gereklidir.
REPORT_CATEGORIES = ("integration",)

RUN_PY = '''"""Üretilen uygulamayı başlatır: backend'i çalıştırır, arayüzü tarayıcıda açar.

    python3 run.py

Kapatmak için Ctrl+C. CM6453 Agent Platform tarafından üretildi.
"""
import socket
import sqlite3
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE / "backend" / "app.py"
FRONTEND = HERE / "frontend" / "index.html"
DB_FILE = HERE / "backend" / "app.db"
SCHEMA = HERE / "database" / "schema.sql"
SAMPLES = HERE / "database" / "seed.sql"


def load_samples():
    """İlk çalıştırmada örnek kayıtları ekler (database/seed.sql); veritabanı varsa dokunmaz."""
    if DB_FILE.exists() or not SAMPLES.exists() or not SCHEMA.exists():
        return 0
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(SCHEMA.read_text(encoding="utf-8"))
            before = conn.total_changes
            conn.executescript(SAMPLES.read_text(encoding="utf-8"))
            added = conn.total_changes - before
        print(f"Örnek veriler eklendi ({added} kayıt)")
        return added
    except sqlite3.Error as exc:
        DB_FILE.unlink(missing_ok=True)   # yarım kalan veritabanı bırakılmaz: uygulama boş başlar
        print(f"Örnek veriler eklenemedi ({exc}); uygulama boş başlıyor")
        return 0
PORT = 9000  # Backend Agent'ın varsayılan portu; arayüz API_BASE ile buna bağlanır


def wait_for_port(port, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def main():
    if not BACKEND.exists():
        sys.exit("backend/app.py yok: bu yapımda backend üretilmemiş.")
    try:  # port doluysa (ör. önceki bir run.py hâlâ açık) yeni backend başlayamaz; sayfa eskisine bağlanır
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
            sys.exit(f"{PORT} portu zaten kullanımda: büyük ihtimalle önceki bir run.py hâlâ açık. "
                     "O pencerede Ctrl+C ile kapatıp yeniden deneyin.")
    except OSError:
        pass
    load_samples()
    server = subprocess.Popen([sys.executable, BACKEND.name], cwd=BACKEND.parent)
    try:
        if not wait_for_port(PORT):
            sys.exit(f"Backend {PORT} portunda açılmadı; çıktıyı yukarıda kontrol edin.")
        print(f"Backend çalışıyor: http://localhost:{PORT}")
        if FRONTEND.exists():
            webbrowser.open(FRONTEND.as_uri())
            print(f"Arayüz açıldı: {FRONTEND}")
        else:
            print("frontend/index.html yok: bu yapımda arayüz üretilmedi (yalnızca API çalışıyor)")
        print("Kapatmak için Ctrl+C")
        server.wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
'''

STATUS_TEXT = {"done": "tamamlandı", "failed": "başarısız", "in_progress": "çalışıyor",
               "pending": "bekliyor"}


def safe_path(path: str) -> Optional[PurePosixPath]:
    """Ajanın verdiği dosya yolunu proje klasörü içinde kalacak şekilde doğrular."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        return None
    pure = PurePosixPath(path.replace("\\", "/").strip())
    if pure.is_absolute() or any(part in ("..", "") for part in pure.parts):
        return None
    if pure.parts[0].startswith(".") or len(pure.parts) > 6:
        return None  # .git, .github vb. ve aşırı derin yollar yazılmaz
    if str(pure) in GENERATED_NAMES:
        return None  # README.md ve run.py'yi platform yazar
    return pure


def collect_files(conn, requirement_id: int) -> dict:
    """Gereksinimin görevlerinin son sonuçlarındaki dosyalar. Aynı yolu iki görev
    yazarsa önceki korunur, sonraki farklı bir adla saklanır (S4-07).
    Yalnızca başarılı sonuçlar alınır; REPORT_CATEGORIES'in raporu her durumda alınır."""
    placeholders = ",".join("?" for _ in REPORT_CATEGORIES)
    rows = conn.execute(
        f"""SELECT t.category, r.output
            FROM tasks t
            JOIN task_results r ON r.id = (SELECT MAX(id) FROM task_results WHERE task_id = t.id)
            WHERE t.requirement_id = ?
              AND (r.result_status = 'done' OR t.category IN ({placeholders}))""",
        (requirement_id, *REPORT_CATEGORIES),
    ).fetchall()
    order = {c: i for i, c in enumerate(PIPELINE)}
    rows.sort(key=lambda r: order.get(r[0], len(order)))
    files = {}
    from conflict_resolution import merge_files, conflict_records, report_section, record_collisions
    for _category, output in rows:
        try:
            parsed = json.loads(output) if output else None
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        incoming = {}
        for path, content in parsed.items():
            safe = safe_path(path)
            if safe is not None and isinstance(content, str):
                incoming[str(safe)] = content
        warnings = merge_files(files, incoming, _category)
        record_collisions(conn, requirement_id, warnings)

    records = conflict_records(conn, requirement_id)
    if records:
        report = 'integration/report.md'
        files[report] = files.get(report, '# Integration report\n') + report_section(records)

    plan = load_plan(conn, requirement_id)  # Sprint 5: parça parça yapımın planı
    if plan:
        files["plan.md"] = plan_markdown(plan)
        for name, text in (plan.get("spec") or {}).items():  # Master'ın belge seti
            if isinstance(text, str) and safe_path(f"docs/{name}") is not None:
                files[f"docs/{name}"] = text

    if files:
        for path, content in review_reports(conn, requirement_id).items():
            safe = safe_path(path)
            if safe is not None and isinstance(content, str):
                files[str(safe)] = content
    return files


def build_readme(progress: dict, files: dict) -> str:
    req = progress["requirement"]
    lines = [
        f"# {req['text'][:80]}",
        "",
        "Bu proje **CM6453 Agent Platform** tarafından üretildi: Master Agent gereksinimi "
        "görevlere böldü, her görevi farklı bir yerel LLM ile çalışan bir ajan yaptı.",
        "",
        "## Gereksinim",
        "",
        req["text"],
        "",
        "## Adımlar",
        "",
        "| Adım | Ajan | Model | Durum | Deneme | Özet |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for s in progress["steps"]:
        note = s["summary"] or (s["error"][:120] if s["error"] else "")
        lines.append(f"| {s['label']} | {s['agent'] or '-'} | {s['model'] or '-'} | "
                     f"{STATUS_TEXT.get(s['status'], s['status'])} | {s['attempts'] or '-'} | "
                     f"{note.replace('|', '/')} |")
    lines += ["", "## Dosyalar", ""]
    lines += [f"- `{path}`" for path in sorted(files)]
    lines += [
        "",
        "## Çalıştırma",
        "",
        "Python 3.10+ yeterli; ek paket gerekmez.",
        "",
        "```bash",
        "python3 run.py",
        "```",
        "",
        "Backend `http://localhost:9000` adresinde açılır, arayüz tarayıcıda açılır.",
    ]
    if "database/seed.sql" in files:
        lines += ["", "İlk çalıştırmada `database/seed.sql`'deki örnek kayıtlar eklenir; baştan başlamak için "
                      "`backend/app.db`'yi silin."]
    if "testing/test_app.py" in files:
        lines += [
            "",
            "Testler:",
            "",
            "```bash",
            "cd backend",
            "PYTHONPATH=. python3 -m unittest discover -s ../testing",
            "```",
        ]
    if "integration/report.md" in files:
        lines += ["", "Entegrasyon raporu (dosyaların birbirine uyup uymadığı): "
                      "[`integration/report.md`](integration/report.md)"]
    reviews = sorted(p for p in files if p.startswith("review/"))
    if reviews:
        lines += ["", "Kod incelemesi raporları (güvenlik açıkları, eksik hata yönetimi): "
                      + ", ".join(f"[`{p}`]({p})" for p in reviews)]
    if progress["state"] != "done":
        lines += ["", f"> Not: yapım tamamlanmadan yazıldı ({progress['done']}/{progress['total']} "
                      "adım). Eksik adımların dosyaları yok."]
    return "\n".join(lines) + "\n"


def project_dir(root: Path, requirement_id: int) -> Path:
    return Path(root) / str(int(requirement_id))


def write_project(conn, requirement_id: int, root: Path) -> Optional[dict]:
    """Gereksinimin klasörünü veritabanındaki son sonuçlarla yeniden yazar.
    Henüz hiç dosya üretilmediyse (ör. sahte LLM) klasör oluşturmaz."""
    files = collect_files(conn, requirement_id)
    if not files:
        return None
    progress = requirement_progress(conn, requirement_id)
    target = project_dir(root, requirement_id)
    target.mkdir(parents=True, exist_ok=True)
    for path, content in files.items():
        dest = target / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    all_files = dict(files)
    all_files["README.md"] = build_readme(progress, files)
    (target / "README.md").write_text(all_files["README.md"], encoding="utf-8")
    if "backend/app.py" in files:
        all_files["run.py"] = RUN_PY
        (target / "run.py").write_text(RUN_PY, encoding="utf-8")
    return {"path": str(target), "files": sorted(all_files)}


def project_files(root: Path, requirement_id: int) -> dict:
    """Klasördeki dosyalar (GitHub'a gönderilecek olanlar)."""
    target = project_dir(root, requirement_id)
    if not target.is_dir():
        return {}
    out = {}
    for file in sorted(target.rglob("*")):
        if not file.is_file():
            continue
        rel = file.relative_to(target).as_posix()
        if rel.startswith(".") or "/." in rel or "__pycache__" in rel or rel.endswith(".db"):
            continue  # çalıştırırken oluşan app.db, önbellek vb. gönderilmez
        try:
            out[rel] = file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return out


def project_zip(root: Path, requirement_id: int) -> Optional[bytes]:
    files = project_files(root, requirement_id)
    if not files:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(f"proje-{int(requirement_id)}/{rel}", content)
    return buf.getvalue()
