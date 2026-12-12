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
    --ekip         Ekip modunda açar: görevler ekip arkadaşlarının panellerindeki
                   "Ekibe katıl" ile eklenen bilgisayarlarda çalışır (panelden de seçilebilir);
                   panel otomatik 0.0.0.0'da açılır. Kurulum: docs/tailscale-setup.md
    --tailscale    (eski) Ajanlar sabit adreslerde (config.TAILSCALE_ENDPOINTS, join.py)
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
from urllib.parse import urlparse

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
from seed_agents import AGENTS as AGENT_CATEGORIES  # noqa: E402
from import_model_scores import AGENT_MODELS  # noqa: E402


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
        # S4-02: 'integration' kategorisi ve Integration Agent kaydı
        from migrate_integration import migrate_integration
        from seed_agents import seed_agents
        migrate_integration(db_path, verbose=False)
        # S4-04: 'review' kategorisi, code_reviews tablosu ve Code Review Agent kaydı
        from migrate_review import migrate_review
        migrate_review(db_path, verbose=False)
        with sqlite3.connect(db_path) as conn:
            seed_agents(conn)
            from migrate_reassign import add_reassign_columns
            add_reassign_columns(conn)
        # Ajan modelleri ve puanları her başlatmada koddaki AGENT_MODELS'ten yazılır. Önceden yalnızca
        # yeni ajan eklenince yazılıyordu; Sprint 5'te Master 9B'ye, backend/testing 7B'ye geçince
        # eski veritabanında 4B / gemma kalıyordu (panel yanlış modeli gösteriyordu).
        from import_model_scores import import_scores
        with contextlib.redirect_stdout(io.StringIO()):
            import_scores()
        _sync_master_model(db_path)
        return "mevcut veritabanı kullanılıyor"

    from seed_agents import seed_agents
    from import_model_scores import import_scores
    from migrate_reassign import add_reassign_columns

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript((DB_DIR / "schema.sql").read_text(encoding="utf-8"))
        seed_agents(conn)
        add_reassign_columns(conn)
    with contextlib.redirect_stdout(io.StringIO()):  # import betiğinin satır satır çıktısını gizle
        import_scores()
    _sync_master_model(db_path)
    return "veritabanı sıfırdan kuruldu"


def _sync_master_model(db_path: Path) -> None:
    """Panelin Master kartı, Master'ın gerçekten kullandığı modeli göstersin (OLLAMA_MASTER_MODEL ile
    değiştirildiyse de). Ölçülmemiş modelin puanları boş kalır."""
    if AGENT_MODELS.get("agent_mahmut") == config.MASTER_MODEL:
        return
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE agents SET model_name = ?, coding_score = NULL, reasoning_score = NULL, "
                     "context_score = NULL WHERE agent_name = 'agent_mahmut'", (config.MASTER_MODEL,))


def tailscale_instructions(endpoints: dict, port: int) -> str:
    """Uzak ajanların kendi bilgisayarlarında çalıştıracağı komutlar."""
    master = f"http://{config.PANEL_TAILSCALE_IP}:{port}"
    lines = [f"Tailscale modu: panel {master} adresinde, uzak ajanlar sonuçlarını buraya gönderir.",
             "Ekip arkadaşları kendi bilgisayarlarında şunu çalıştırmalı:"]
    for name, url in endpoints.items():
        parsed = urlparse(url)
        if parsed.hostname in ("localhost", "127.0.0.1"):
            lines.append(f"  {name}: bu bilgisayarda başlatılıyor ({url})")
            continue
        category = AGENT_CATEGORIES.get(name, "?")
        model = AGENT_MODELS.get(name, "?")
        lines.append(f"  {name} ({parsed.hostname}): python3 worker-agents/common/agent_server.py "
                     f"--name {name} --category {category} --port {parsed.port} "
                     f"--model {model} --master-url {master}")
    return "\n".join(lines)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="CM6453 sistemini tek komutla başlatır.")
    parser.add_argument("--fresh", action="store_true", help="Veritabanını sıfırdan kur")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1",
                        help="0.0.0.0 verilirse panel ağdaki diğer bilgisayarlardan da açılır")
    parser.add_argument("--no-browser", action="store_true", help="Tarayıcıyı açma")
    parser.add_argument("--tailscale", action="store_true",
                        help="Ajanlar Tailscale'deki bilgisayarlarda (config.TAILSCALE_ENDPOINTS)")
    parser.add_argument("--model", default=None,
                        help="Yerel modda bütün ajanlar bu Ollama modelini kullanır (ör. "
                             "qwen2.5-coder:7b): tek bilgisayarda modeller arasında yükleme "
                             "beklemesi olmaz")
    parser.add_argument("--master", default=None,
                        help="Master'ın yerel modeli (ör. qwen2.5-coder:7b); panelden de değiştirilebilir")
    parser.add_argument("--ekip", action="store_true",
                        help="Ekip modu: görevler 'Ekibe katıl' ile eklenen bilgisayarlara gider")
    args = parser.parse_args(argv)
    if args.ekip and args.tailscale:
        parser.error("--ekip ve --tailscale birlikte kullanılamaz")
    endpoints = config.TAILSCALE_ENDPOINTS if args.tailscale else config.AGENT_ENDPOINTS
    if (args.tailscale or args.ekip) and args.host == "127.0.0.1":
        args.host = "0.0.0.0"  # uzaktaki ajanlar sonuçlarını panele gönderebilsin

    if args.master:
        config.MASTER_MODEL = args.master   # prepare_database Master kartını bu modelle yazar
    db_path = Path(config.DB_PATH)
    db_note = prepare_database(db_path, args.fresh)

    # S3-05: yerel ajanlar görev sonuçlarını panelin /api/results adresine gönderir
    from github_publisher import GitHubSession
    extra = {"model_override": args.model} if args.model else {}
    control = ControlCenter(db_path, endpoints=endpoints, master_url=f"http://127.0.0.1:{args.port}",
                            github=GitHubSession(), **extra)
    if args.model:
        print(f"Yerel ajanların hepsi {args.model} modelini kullanacak.")
    control.events.add("system", f"Sistem başlatıldı ({db_note})")
    if args.tailscale:
        print(tailscale_instructions(endpoints, args.port))
    if args.ekip:
        control.set_network("team")  # yerel ajan başlatılmaz; ekip bilgisayarları beklenir
        print(f"Ekip modu: ekip arkadaşları kendi panellerinde 'Ekibe katıl' kartından "
              f"Master adresi olarak http://{config.PANEL_TAILSCALE_IP}:{args.port} girer.")
    else:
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
