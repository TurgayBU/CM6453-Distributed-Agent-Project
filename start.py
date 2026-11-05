"""
Tüm sistemi tek komutla başlatır:

    python3 start.py

1. Veritabanı yoksa kurar (tablolar, ajanlar, ölçülmüş model puanları)
2. Bu bilgisayardaki worker ajanları başlatır (shared/config.py -> AGENT_ENDPOINTS)
3. Ajanları sürekli yoklayan izleyiciyi başlatır
4. Paneli açar: http://localhost:8000

Gerisi tarayıcıdan yapılır: gereksinim yaz, görevleri dağıt, ajanları aç/kapat,
mesaj akışını izle. Kapatmak için bu terminalde Ctrl+C.

Seçenekler:
    --fresh        Veritabanını silip sıfırdan kurar
    --port 8000    Panelin portu
    --host 0.0.0.0 Paneli ekipteki diğer bilgisayarlara (Tailscale) açar
    --no-browser   Tarayıcıyı otomatik açmaz
"""
import argparse
import contextlib
import io
import sqlite3
import sys
import threading
import webbrowser
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("Python 3.10 veya üstü gerekir. Şu anki sürüm: " + sys.version.split()[0])

try:
    import requests  # noqa: F401
except ImportError:
    sys.exit("'requests' kütüphanesi eksik. Önce şunu çalıştırın:\n"
             "    pip install -r requirements.txt\n"
             "(Sanal ortamı açmayı unutmayın: source .venv/bin/activate)")

ROOT = Path(__file__).resolve().parent
DB_DIR = ROOT / "worker-agents" / "database-agent" / "db"
for p in (ROOT, ROOT / "master-agent", ROOT / "requirements-service", DB_DIR):
    sys.path.insert(0, str(p))

from shared import config  # noqa: E402
from control_center import ControlCenter  # noqa: E402
import server as panel  # noqa: E402


def prepare_database(db_path: Path, fresh: bool) -> str:
    """Veritabanını hazırlar; ne yapıldığını kısa bir cümleyle döndürür."""
    if fresh and db_path.exists():
        db_path.unlink()
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE agents SET status = 'offline'")  # gerçek durum yoklamayla gelir
        # S3-07: eski veritabanına task_results / task_dependencies ve eksik sütunlar eklenir
        from migrate_task_results import migrate_database
        migrate_database(db_path, verbose=False)
        return "mevcut veritabanı kullanılıyor"

    from seed_agents import seed_agents
    from import_model_scores import import_scores

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
    with contextlib.redirect_stdout(io.StringIO()):  # import betiğinin satır satır çıktısını gizle
        import_scores()
    return "veritabanı sıfırdan kuruldu"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="CM6453 sistemini tek komutla başlatır.")
    parser.add_argument("--fresh", action="store_true", help="Veritabanını sıfırdan kur")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1",
                        help="0.0.0.0 verilirse panel ağdaki diğer bilgisayarlardan da açılır")
    parser.add_argument("--no-browser", action="store_true", help="Tarayıcıyı açma")
    args = parser.parse_args(argv)

    db_path = Path(config.DB_PATH)
    db_note = prepare_database(db_path, args.fresh)

    # S3-05: yerel ajanlar görev sonuçlarını panelin /api/results adresine gönderir
    control = ControlCenter(db_path, master_url=f"http://127.0.0.1:{args.port}")
    control.events.add("system", f"Sistem başlatıldı ({db_note})")
    control.start_local_agents()
    control.poll_once()
    control.start_polling()

    try:
        server = panel.make_server(args.host, args.port, db_path=db_path, control=control)
    except OSError:
        control.shutdown()
        sys.exit(f"Port {args.port} kullanımda. Sistem zaten açık olabilir; "
                 f"tarayıcıda http://localhost:{args.port} adresini deneyin "
                 f"ya da başka port verin: python3 start.py --port 8080")

    url = f"http://localhost:{args.port}/index.html"
    print(f"Sistem çalışıyor → {url}")
    print("Her şeyi panelden takip edebilirsiniz. Kapatmak için Ctrl+C.")
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nKapatılıyor...")
    finally:
        server.server_close()
        control.shutdown()


if __name__ == "__main__":
    main()
