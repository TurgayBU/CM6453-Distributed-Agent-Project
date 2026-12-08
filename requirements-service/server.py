"""
Requirement Service — HTTP sunucusu (S1-04)
==========================================

Yalnızca Python standart kütüphanesi kullanır (pip install gerekmez).

    python requirements-service/server.py            # http://localhost:8000
    python requirements-service/server.py --port 9000

- web/ klasörünü statik olarak sunar → http://localhost:8000/requirements.html
- POST /api/prompts         proje açıklamasından 4 adımlı prompt hattı üretir ve kaydeder
- GET  /api/prompts         kayıtlı hatların listesi (en yeni önce)
- GET  /api/prompts/<id>    tek bir kayıtlı hat
- GET  /api/health          sağlık kontrolü
- POST /api/results         S3-05: ajanın TASK_RESULT mesajı (görev done / failed olur)
- POST /api/network         ağ modu: {"mode": "local" | "team" | "tailscale"} (ajanlar nerede çalışıyor)
- POST /api/pool/next       ekip modu: katılan bilgisayar "bana iş var mı?" diye sorar
- POST /api/pool/leave      ekip modu: bilgisayar ekipten ayrılır
- GET  /api/pool/info       ekip modu açık mı, kaç bilgisayar bağlı (ağdaki kartlar açık ekipleri bulur)
- GET  /api/pool/local      "Ekibe katıl" kartı: bu bilgisayarın IP'si, modelleri, durumu
- POST /api/pool/local/start|stop  bu bilgisayarı bir Master'ın ekibine kat / ayır
- GET  /api/github/status   GitHub oturumu (yalnızca bu bilgisayardan, panelin kendi sayfasından)
- POST /api/github/login    device flow başlatır {"remember": bool}; /logout, /cancel
- POST /api/github/publish  projeyi kullanıcının hesabında yeni repoya gönderir
- GET  /api/project.zip     üretilen projeyi zip olarak indirir (?requirement_id=N)
- GET  /api/progress        son gereksinimin yapım ilerlemesi (?requirement_id=N ile başkası)
- GET  /api/output/<task_id> görevin ürettiği dosyalar (kod görüntüleyici için)
- POST /api/tests/rerun     S4-03: kayıtlı testleri güncel backend'e karşı yeniden çalıştırır (LLM'siz)

Üretilen her hat generated/<requirement_id>.json olarak saklanır.
Master Agent ileride bu dosyaları (veya API'yi) okuyup adımları sırayla çalıştırabilir.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import threading
from pathlib import Path
from urllib.parse import urlparse

SERVICE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SERVICE_DIR))

from prompt_builder import ProjectSpec, ValidationError, build_pipeline  # noqa: E402

PROJECT_ROOT = SERVICE_DIR.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "master-agent"))
from shared import protocol  # noqa: E402
from result_receiver import ResultError, receive_result  # noqa: E402
from progress import requirement_progress, task_output  # noqa: E402
from team_pool import is_pool_agent  # noqa: E402
WEB_DIR = PROJECT_ROOT / "web"
DEFAULT_OUTPUT_DIR = SERVICE_DIR / "generated"
DEFAULT_DB_PATH = PROJECT_ROOT / "worker-agents" / "database-agent" / "db" / "agents.db"
SCHEMA_PATH = PROJECT_ROOT / "worker-agents" / "database-agent" / "db" / "schema.sql"
MAX_BODY_BYTES = 1_000_000
ID_RE = re.compile(r"^req-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")

CATEGORY_META = {
    "master": {"role": "Master Agent", "icon": "crown", "color": "purple"},
    "scrum_master": {"role": "Scrum Master", "icon": "clipboard-list", "color": "purple"},
    "frontend": {"role": "Frontend Agent", "icon": "layout", "color": "blue"},
    "backend": {"role": "Backend Agent", "icon": "server", "color": "cyan"},
    "database": {"role": "Database Agent", "icon": "database", "color": "emerald"},
    "testing": {"role": "Testing Agent", "icon": "test-tubes", "color": "amber"},
    "integration": {"role": "Integration Agent", "icon": "git-merge", "color": "rose"},
    "review": {"role": "Code Review Agent", "icon": "shield-check", "color": "blue"},
}

DEFAULT_SEED_AGENTS = [
    ("agent_mahmut", "master", "online", "qwen3.5:4b (no-think)", 57, 83, 80),
    ("agent_melisa", "frontend", "online", "qwen2.5-coder:7b", 79, 73, 73),
    ("agent_merve", "backend", "online", "gemma3:4b", 76, 73, 73),
    ("agent_esra", "database", "busy", "qwen2.5-coder:7b", 79, 73, 73),
    ("agent_okan", "testing", "offline", "gemma3:4b", 76, 73, 73),
    ("agent_ilayda", "integration", "offline", "gemma3:4b", 76, 73, 73),
    ("agent_melisa_review", "review", "offline", "qwen2.5-coder:7b", 79, 73, 73),
    ("agent_turgay", "scrum_master", "online", "qwen2.5:7b", 72, 77, 73),
]


def get_db_connection(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """SQLite veritabanı bağlantısı açar; gerekirse tabloyu oluşturur ve tohumlar."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    # Tablo var mı kontrol et, yoksa oluştur
    has_agents = conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='agents'"
    ).fetchone()[0]

    if not has_agents and SCHEMA_PATH.exists():
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

    # Tablo boşsa varsayılan ajanları ekle
    count = conn.execute("SELECT count(*) FROM agents").fetchone()[0]
    if count == 0:
        conn.executemany(
            """
            INSERT OR IGNORE INTO agents
                (agent_name, category, status, model_name, coding_score, reasoning_score, context_score)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            DEFAULT_SEED_AGENTS,
        )
        conn.commit()

    return conn


def fetch_agents_list(db_path: Path = DEFAULT_DB_PATH) -> list[dict]:
    """Tüm ajanları durumları ve yetenek puanlarıyla birlikte döndürür."""
    with get_db_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, agent_name, category, status, model_name,
                   coding_score, reasoning_score, context_score, evaluated_at
            FROM agents
            ORDER BY id ASC
            """
        ).fetchall()

        # Aktif görevleri bul (eğer tasks tablosu varsa)
        active_tasks = {}
        has_tasks = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='tasks'"
        ).fetchone()[0]
        if has_tasks:
            try:
                task_rows = conn.execute(
                    """
                    SELECT t.task_id, a.agent_name
                    FROM tasks t
                    JOIN task_routing tr ON tr.task_id = t.id
                    JOIN agents a ON tr.agent_id = a.id
                    WHERE t.status = 'in_progress'
                    """
                ).fetchall()
                for tr in task_rows:
                    active_tasks[tr["agent_name"]] = tr["task_id"]
            except sqlite3.OperationalError:
                pass

        agents = []
        now_iso = datetime.now(timezone.utc).isoformat()
        for r in rows:
            cat = r["category"] or "backend"
            meta = CATEGORY_META.get(cat, {"role": r["agent_name"], "icon": "bot", "color": "purple"})

            # Görev var mı?
            curr_task = active_tasks.get(r["agent_name"])
            if not curr_task and r["status"] == "busy":
                curr_task = f"T-00{r['id']}"

            # Kalp atışı
            heartbeat = now_iso if r["status"] in ("online", "busy") else r["evaluated_at"]

            agents.append({
                "id": r["id"],
                "agent_id": r["agent_name"].lower().replace(" ", "-"),
                "agent_name": r["agent_name"],
                "role": meta["role"],
                "category": cat,
                "status": r["status"] or "offline",
                "model_name": r["model_name"] or "llama3.2",
                # Ölçülmemiş puan 0 değil, boş kalır: panel "puan ölçülmedi" der (0 "çok kötü
                # model" gibi okunuyordu; qwen3.5:9b-q8_0'ın model_eval sonucu yoktu)
                "coding_score": r["coding_score"],
                "reasoning_score": r["reasoning_score"],
                "context_score": r["context_score"],
                "skills": {k: v for k, v in (("coding", r["coding_score"]),
                                             ("reasoning", r["reasoning_score"]),
                                             ("context", r["context_score"])) if v is not None},
                "evaluated_at": r["evaluated_at"],
                "last_heartbeat": heartbeat,
                "current_task": curr_task,
                "icon": meta["icon"],
                "color": meta["color"],
            })
        return agents


def update_agent_status(agent_name: str, status: str, db_path: Path = DEFAULT_DB_PATH) -> dict:
    """Belirli bir ajanın anlık durumunu günceller."""
    if status not in ("online", "busy", "offline"):
        raise ValidationError({"status": f"Geçersiz durum: {status}. 'online', 'busy', 'offline' olmalıdır."})

    with get_db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT id FROM agents WHERE agent_name = ?", (agent_name,)
        ).fetchone()
        if not row:
            raise ValidationError({"agent_name": f"Ajan bulunamadı: {agent_name}"})

        conn.execute(
            "UPDATE agents SET status = ? WHERE agent_name = ?",
            (status, agent_name),
        )
        conn.commit()

    return {"status": "ok", "agent_name": agent_name, "new_status": status}


class RequirementHandler(SimpleHTTPRequestHandler):
    output_dir: Path = DEFAULT_OUTPUT_DIR
    db_path: Path = DEFAULT_DB_PATH
    # start.py ile çalıştırıldığında ControlCenter nesnesi; tek başına çalışırken None
    control = None

    def log_message(self, fmt, *args):  # panel her 2 sn'de istek atıyor, terminali doldurmasın
        pass

    # ---------- yardımcılar ----------
    def _send_json(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # İstemci cevabı beklemeden bağlantıyı kapattı (sekme kapandı, ajan zaman aşımına
            # uğrayıp sonucu yeniden gönderecek). İşlem zaten yapıldı; hata dökümü basılmaz.
            self.close_connection = True

    def _cors(self) -> None:
        # index.html başka bir sunucudan (ör. Live Server) açılırsa da çalışsın.
        # GitHub, proje indirme, test çalıştırma ve ekibe katılma adresleri hariç: başka
        # siteler bunlara erişemesin.
        if self.path.startswith(("/api/github", "/api/project.zip", "/api/tests/rerun", "/api/pool/local")):
            return
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ValidationError({"body": "Boş istek"})
        if length > MAX_BODY_BYTES:
            raise ValidationError({"body": f"İstek {MAX_BODY_BYTES} bayttan büyük olamaz"})
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValidationError({"body": "Geçerli JSON değil"})

    # ---------- HTTP metotları ----------
    def do_OPTIONS(self):  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self._cors()
        self.end_headers()

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        query = self.path.split("?", 1)[1] if "?" in self.path else ""

        if path == "/api/health":
            return self._send_json(HTTPStatus.OK, {
                "status": "ok",
                "database": str(self.db_path),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })

        if path == "/api/system":
            return self._send_json(HTTPStatus.OK, self._system_info())

        if path == "/api/pool/info":  # açık ekip var mı? (ağdan sorulur, yalnızca özet bilgi)
            if self.control is None:
                return self._send_json(HTTPStatus.OK, {"team_mode": False})
            return self._send_json(HTTPStatus.OK, self.control.pool_info())

        if path == "/api/pool/local":
            if not self._private_request():
                return
            return self._send_json(HTTPStatus.OK, self.control.join_status(refresh="refresh=1" in query))

        if path == "/api/events":
            if self.control is None:
                return self._send_json(HTTPStatus.OK, [])
            after = 0
            for part in query.split("&"):
                if part.startswith("after=") and part[6:].isdigit():
                    after = int(part[6:])
            return self._send_json(HTTPStatus.OK, self.control.events.since(after))

        if path == "/api/agents":
            try:
                agents = fetch_agents_list(self.db_path)
                if self.control is not None:
                    # ekip modu: sanal "ekip" ajanı ve katılan bilgisayarlar ajan
                    # kartlarında değil, Ekip kartında gösterilir
                    agents = [a for a in agents if not is_pool_agent(a["agent_name"])]
                    for agent in agents:
                        agent.update(self.control.agent_runtime(agent["agent_name"]))
                return self._send_json(HTTPStatus.OK, agents)
            except Exception as e:
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)})

        if path == "/api/tasks":
            # Görev listesi
            status_filter = None
            if query:
                for part in query.split("&"):
                    if part.startswith("status="):
                        status_filter = part.split("=", 1)[1]
            tasks = self._list_tasks(status_filter)
            return self._send_json(HTTPStatus.OK, tasks)

        if path == "/api/activities":
            return self._send_json(HTTPStatus.OK, self._list_activities())

        if path == "/api/master/models":   # Master kartındaki model seçimi
            if self.control is None:
                return self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "start.py ile başlatın"})
            return self._send_json(HTTPStatus.OK, self.control.master_models())
        if path == "/api/progress":
            req_id = None
            for part in query.split("&"):
                if part.startswith("requirement_id=") and part[15:].isdigit():
                    req_id = int(part[15:])
            try:
                with get_db_connection(self.db_path) as conn:
                    data = requirement_progress(conn, req_id)
            except sqlite3.Error as exc:
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            # Henüz gereksinim yoksa boş cevap (panel "henüz yapım yok" der)
            if data and self.control is not None:
                data["project"] = self.control.project_info(data["requirement"]["id"])
            return self._send_json(HTTPStatus.OK, data or {"requirement": None, "steps": []})

        if path == "/api/github/status":
            return self._github(path)

        if path == "/api/project.zip":
            if not self._private_request():
                return
            req_id = None
            for part in query.split("&"):
                if part.startswith("requirement_id=") and part[15:].isdigit():
                    req_id = int(part[15:])
            try:
                req_id, data = self.control.project_archive(req_id)
            except KeyError as exc:
                return self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc).strip("'\"")})
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="proje-{req_id}.zip"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path.startswith("/api/output/"):
            task_id = path.rsplit("/", 1)[-1]
            try:
                with get_db_connection(self.db_path) as conn:
                    data = task_output(conn, task_id)
            except sqlite3.Error as exc:
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            if data is None:
                return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Görev bulunamadı"})
            return self._send_json(HTTPStatus.OK, data)

        if path == "/api/prompts":
            return self._send_json(HTTPStatus.OK, self._list_saved())

        if path.startswith("/api/prompts/"):
            req_id = path.rsplit("/", 1)[-1]
            file = self.output_dir / f"{req_id}.json"
            if not ID_RE.match(req_id) or not file.exists():
                return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Kayıt bulunamadı"})
            return self._send_json(HTTPStatus.OK, json.loads(file.read_text("utf-8")))

        if path.startswith("/api/"):
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen endpoint"})

        return super().do_GET()  # web/ altındaki statik dosyalar

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")

        if path == "/api/agents/refresh":
            try:
                agents = fetch_agents_list(self.db_path)
                return self._send_json(HTTPStatus.OK, {
                    "status": "refreshed",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "agents": agents,
                })
            except Exception as e:
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)})

        if path in ("/api/run", "/api/reset", "/api/agents/power", "/api/network", "/api/tests/rerun"):
            return self._control_post(path)

        if path == "/api/results":
            return self._receive_result()

        if path in ("/api/pool/next", "/api/pool/leave"):
            return self._pool(path)

        if path in ("/api/pool/local/start", "/api/pool/local/stop"):
            return self._pool_local(path)

        if path.startswith("/api/github/"):
            return self._github(path)

        if path in ("/api/agents/status", "/api/agents/update"):
            try:
                data = self._read_json()
                agent_name = data.get("agent_name") or data.get("name")
                status = data.get("status")
                if not agent_name or not status:
                    return self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "'agent_name' ve 'status' zorunludur."},
                    )
                result = update_agent_status(agent_name, status, self.db_path)
                return self._send_json(HTTPStatus.OK, result)
            except ValidationError as exc:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz girdi", "fields": exc.errors})
            except Exception as e:
                return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)})

        if path == "/api/prompts":
            try:
                spec = ProjectSpec.from_dict(self._read_json())
            except ValidationError as exc:
                return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz girdi", "fields": exc.errors})

            pipeline = build_pipeline(spec).to_dict()
            self.output_dir.mkdir(parents=True, exist_ok=True)
            (self.output_dir / f"{pipeline['requirement_id']}.json").write_text(
                json.dumps(pipeline, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return self._send_json(HTTPStatus.CREATED, pipeline)

        return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen endpoint"})

    # ---------- görev sonuçları (S3-05) ----------
    def _receive_result(self):
        """Ajanın TASK_RESULT mesajını alır; görev done / failed olur."""
        try:
            message = self._read_json()
            if self.control is not None:
                info = self.control.handle_result(message)
            else:
                with get_db_connection(self.db_path) as conn:
                    info = receive_result(conn, message)
        except ValidationError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz girdi", "fields": exc.errors})
        except protocol.ProtocolError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except ResultError as exc:
            return self._send_json(exc.status, {"error": str(exc)})
        except Exception as exc:
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
        return self._send_json(HTTPStatus.OK, info)

    # ---------- ekip modu ----------
    def _pool(self, path: str):
        """Katılan bilgisayarlar soruyor (Tailscale ağından gelir; GitHub gibi kapalı değil:
        yalnızca görev alır ve varlık bildirir)."""
        if self.control is None:
            return self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "Sistem tek dosyadan başlatılmadı. 'python3 start.py' ile başlatın."})
        try:
            data = self._read_json()
            if not isinstance(data, dict):
                raise ValueError("JSON nesnesi bekleniyor")
            name = str(data.get("name") or "")
            if path == "/api/pool/leave":
                self.control.pool_leave(name)
                return self._send_json(HTTPStatus.OK, {"left": True})
            ip = data.get("ip")
            ip = str(ip)[:45] if ip else None
            plat = data.get("platform")
            busy = data.get("busy")
            return self._send_json(HTTPStatus.OK, self.control.pool_next(
                name, str(data.get("model") or ""), ip=ip,
                platform=str(plat)[:30] if plat else None,
                busy=busy if isinstance(busy, bool) else None))
        except ValidationError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz girdi", "fields": exc.errors})
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def _pool_local(self, path: str):
        """Bu panelin bir ekibe katılması: yalnızca bu bilgisayardan."""
        if not self._private_request():
            return
        try:
            if path == "/api/pool/local/stop":
                return self._send_json(HTTPStatus.OK, self.control.leave_team())
            data = self._read_json()
            master = str(data.get("master_url") or "").strip()
            parsed = urlparse(master)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError("Master adresi http://IP:8000 biçiminde olmalı")
            return self._send_json(HTTPStatus.OK, self.control.join_team(
                master, str(data.get("name") or ""), str(data.get("model") or "")))
        except ValidationError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz girdi", "fields": exc.errors})
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    # ---------- kontrol merkezi (start.py) ----------
    def _system_info(self) -> dict:
        if self.control is None:
            return {"managed": False}
        info = {"managed": True, "endpoints": self.control.endpoints,
                "local_agents": sorted(self.control.local),
                "network": self._network_info()}
        try:
            info["llm"] = self.control.llm_status()
        except Exception as exc:
            info["llm"] = {"ollama": False, "error": str(exc)}
        return info

    # ---------- GitHub (yalnızca bu bilgisayardan, panelin kendi sayfasından) ----------
    LOCAL_CLIENTS = ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _private_request(self, what: str = "GitHub işlemleri") -> bool:
        """GitHub ve proje indirme adresleri kullanıcının hesabına/çıktısına dokunur:
        - Tailscale'deki başka bir bilgisayardan gelen istek reddedilir (403).
        - Başka bir web sitesinin tarayıcı üzerinden attığı istek reddedilir: Origin
          başlığı varsa panelin kendi adresi olmalı (CORS '*' bu adreslere uygulanmaz)."""
        if self.control is None:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "Sistem tek dosyadan başlatılmadı. 'python3 start.py' ile başlatın."})
            return False
        if self.client_address[0] not in self.LOCAL_CLIENTS:
            self._send_json(HTTPStatus.FORBIDDEN, {
                "error": f"{what} yalnızca paneli çalıştıran bilgisayardan yapılabilir."})
            return False
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlparse(origin)
            port = self.server.server_address[1]
            if parsed.hostname not in ("localhost", "127.0.0.1") or parsed.port != port:
                self._send_json(HTTPStatus.FORBIDDEN, {
                    "error": "Bu istek panelin kendi sayfasından gelmedi; reddedildi."})
                return False
        return True

    def _github(self, path: str):
        if not self._private_request():
            return
        github = self.control.github
        if github is None:
            return self._send_json(HTTPStatus.SERVICE_UNAVAILABLE,
                                   {"error": "GitHub bağlantısı bu panelde etkin değil."})
        from github_publisher import GitHubError
        try:
            if path == "/api/github/status":
                return self._send_json(HTTPStatus.OK, github.status())
            if path == "/api/github/login":
                data = self._read_json()
                return self._send_json(HTTPStatus.OK, github.start_login(bool(data.get("remember"))))
            if path == "/api/github/cancel":
                github.cancel_login()
                return self._send_json(HTTPStatus.OK, github.status())
            if path == "/api/github/logout":
                github.logout()
                return self._send_json(HTTPStatus.OK, github.status())
            if path == "/api/github/publish":
                data = self._read_json()
                return self._send_json(HTTPStatus.OK, self.control.publish_github(data.get("requirement_id")))
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen GitHub işlemi"})
        except GitHubError as exc:
            return self._send_json(exc.status if 400 <= exc.status < 600 else 502, {"error": str(exc)})
        except KeyError as exc:
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc).strip("'\"")})
        except (ValueError, RuntimeError) as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    # ---------- ağ modu ----------
    def _panel_address(self) -> tuple:
        host, port = self.server.server_address[:2]
        return str(host), int(port)

    def _update_remote_listener(self) -> None:
        """Tailscale modunda uzak ajanlar sonuçlarını panelin Tailscale IP'sine gönderir.
        Panel yalnızca 127.0.0.1'de dinliyorsa o IP'de ikinci bir dinleyici açılır;
        yerel moda dönünce kapatılır. 0.0.0.0'da dinleyen panelin buna ihtiyacı yok."""
        control = self.control
        host, port = self._panel_address()
        if control.network not in ("tailscale", "team") or host in ("0.0.0.0", "", "::"):
            for server in control.extra_listeners.values():
                server.shutdown()
                server.server_close()
            control.extra_listeners.clear()
            return
        info = control.network_info(port)
        ip = info["tailscale_ip"]
        if not ip or ip in control.extra_listeners:
            return
        try:
            server = ThreadingHTTPServer((ip, port), self.server.RequestHandlerClass)
        except OSError as exc:
            error = f"Panel {ip}:{port} adresinde açılamadı: {exc}"
            if getattr(control, "listener_error", None) != error:  # her denemede tekrar yazma
                control.events.add("error", error)
            control.listener_error = error
            return
        control.listener_error = None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        control.extra_listeners[ip] = server
        control.events.add("system", f"Panel uzak ajanlar için http://{ip}:{port} adresinde de dinliyor")

    def _network_info(self) -> dict:
        host, port = self._panel_address()
        info = self.control.network_info(port)
        ip = info["tailscale_ip"]
        if info["mode"] in ("tailscale", "team") and host not in ("0.0.0.0", "", "::") and \
                ip and ip not in self.control.extra_listeners:
            # Ekip moduna geçildiğinde IP henüz bulunamamış ya da Tailscale sonradan bağlanmış
            # olabilir: panel durumu her istendiğinde (birkaç saniyede bir) yeniden denenir
            self._update_remote_listener()
        if host in ("0.0.0.0", "", "::"):
            info["reachable"] = True
        else:
            info["reachable"] = bool(info["tailscale_ip"]) and info["tailscale_ip"] in self.control.extra_listeners
        if info["mode"] == "team" and not info["tailscale_ip"]:
            info["warning"] = ("Bu bilgisayarda Tailscale IP'si bulunamadı. Tailscale açık ve bağlı "
                               "olmalı; yoksa ekip arkadaşlarının bilgisayarları bu panele ulaşamaz.")
        elif info["mode"] == "team" and not info["reachable"]:
            info["warning"] = getattr(self.control, "listener_error", None) or \
                "Panel Tailscale adresinde açılamadı; olay akışındaki hataya bakın."
        elif info["mode"] == "tailscale" and not info["tailscale_ip"]:
            info["warning"] = ("Bu bilgisayarda Tailscale IP'si bulunamadı. Tailscale uygulaması "
                               "açık ve bağlı mı? Uzak ajanlar sonuç gönderemez.")
        elif info["mode"] == "tailscale" and not info["reachable"]:
            info["warning"] = "Panel Tailscale adresinde açılamadı; olay akışındaki hataya bakın."
        elif info["mode"] != "team" and info["tailscale_ip"] and \
                info["tailscale_ip"] != info["configured_ip"]:
            # Ekip modunda Master, "Ekip"i seçen bilgisayardır; config'teki adres yalnızca
            # eski (--tailscale) yöntem ve hiç açık ekip bulunamazsa varsayılan içindir
            info["warning"] = (f"Bu bilgisayarın Tailscale IP'si {info['tailscale_ip']}, "
                               f"config'te {info['configured_ip']} yazıyor. Komutlarda doğru "
                               "adres kullanılıyor; config.PANEL_TAILSCALE_IP'yi güncelleyin.")
        return info

    def _control_post(self, path: str):
        if self.control is None:
            return self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": "Sistem tek dosyadan başlatılmadı. 'python3 start.py' ile başlatın."})
        try:
            if path == "/api/run":
                data = self._read_json()
                result = self.control.run(data.get("requirement", ""), data.get("llm", "mock"),
                                          data.get("build_mode") or None)
                return self._send_json(HTTPStatus.OK, result)
            if path == "/api/reset":
                return self._send_json(HTTPStatus.OK, self.control.reset())
            if path == "/api/master/model":
                return self._send_json(HTTPStatus.OK,
                                       self.control.set_master_model(self._read_json().get("model", "")))
            if path == "/api/network":
                mode = str(self._read_json().get("mode", ""))
                self.control.set_network(mode)
                self._update_remote_listener()
                return self._send_json(HTTPStatus.OK, self._network_info())
            if path == "/api/tests/rerun":
                # Üretilen kodu bu bilgisayarda çalıştırır: yalnızca panelin kendi sayfasından
                # ve bu bilgisayardan (Tailscale'deki başka bilgisayar ya da başka bir site değil)
                if not self._private_request("Testleri yeniden çalıştırma"):
                    return
                data = self._read_json()
                task_id = str(data.get("task_id") or "").strip()
                if not task_id:
                    raise ValueError("'task_id' zorunludur")
                return self._send_json(HTTPStatus.OK, self.control.rerun_tests(task_id))
            data = self._read_json()
            result = self.control.set_power(data.get("agent_name", ""), bool(data.get("on")))
            return self._send_json(HTTPStatus.OK, result)
        except ValidationError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Geçersiz girdi", "fields": exc.errors})
        except KeyError as exc:
            code = HTTPStatus.NOT_FOUND if path == "/api/tests/rerun" else HTTPStatus.BAD_REQUEST
            return self._send_json(code, {"error": str(exc).strip("'\"")})
        except ValueError as exc:
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc).strip("'\"")})
        except RuntimeError as exc:
            return self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except Exception as exc:
            return self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    def _list_tasks(self, status_filter: str | None = None) -> list[dict]:
        """Veritabanındaki veya prompt hattındaki görevleri listeler."""
        try:
            with get_db_connection(self.db_path) as conn:
                has_tasks = conn.execute(
                    "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='tasks'"
                ).fetchone()[0]
                if has_tasks:
                    query = """
                        SELECT t.task_id, t.category AS task_type, t.title, t.description,
                               t.status,
                               strftime('%Y-%m-%dT%H:%M:%SZ', t.created_at) AS created_at,  -- SQLite UTC tutar
                               CASE WHEN tr.dispatch_status = 'sent' THEN a.agent_name END AS assigned_agent,
                               tr.error_message AS error
                        FROM tasks t
                        LEFT JOIN task_routing tr ON tr.task_id = t.id
                        LEFT JOIN agents a ON a.id = tr.agent_id
                    """
                    params = ()
                    if status_filter and status_filter != "all":
                        query += " WHERE t.status = ?"
                        params = (status_filter,)
                    query += " ORDER BY t.id DESC"
                    rows = conn.execute(query, params).fetchall()
                    if rows or self.control is not None:
                        return [dict(r) for r in rows]
        except Exception:
            pass

        # Varsayılan görevler
        defaults = [
            {
                "task_id": "T-001",
                "task_type": "frontend",
                "description": "Agent durum izleme arayüzünü bağla (S2-07)",
                "assigned_agent": "agent_melisa",
                "status": "in_progress",
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
            {
                "task_id": "T-002",
                "task_type": "database",
                "description": "Agent yetenek tablosu ve skor aktarımı (S2-01)",
                "assigned_agent": "agent_esra",
                "status": "done",
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
            {
                "task_id": "T-003",
                "task_type": "backend",
                "description": "Agent status izleme backend altyapısı (S2-06)",
                "assigned_agent": "agent_merve",
                "status": "done",
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
            {
                "task_id": "T-004",
                "task_type": "testing",
                "description": "Ajan seçim ve durum testleri",
                "assigned_agent": "agent_okan",
                "status": "pending",
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        ]
        if status_filter and status_filter != "all":
            defaults = [t for t in defaults if t["status"] == status_filter]
        return defaults

    def _list_activities(self) -> list[dict]:
        """Ajan ve görev aktivitelerini anlık olarak listeler."""
        now = datetime.now(timezone.utc).isoformat()
        return [
            {
                "type": "heartbeat",
                "message": "Ajan durum kontrolü tamamlandı — Tüm servisler izleniyor.",
                "time": now,
            },
            {
                "type": "task_start",
                "message": "S2-07: Frontend agent durum izleme canlı API bağlantısı sağlandı (agent_melisa).",
                "time": now,
            },
            {
                "type": "agent_online",
                "message": "agent_melisa (Frontend Agent) çevrimiçi duruma geçti.",
                "time": now,
            },
            {
                "type": "agent_online",
                "message": "agent_merve (Backend Agent) çevrimiçi duruma geçti.",
                "time": now,
            },
            {
                "type": "task_done",
                "message": "Model değerlendirme zor skorları başarıyla aktarıldı (S2-01).",
                "time": now,
            },
        ]

    def _list_saved(self):
        items = []
        for file in sorted(self.output_dir.glob("req-*.json"), reverse=True):
            try:
                data = json.loads(file.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            items.append({
                "requirement_id": data.get("requirement_id"),
                "created_at": data.get("created_at"),
                "name": data.get("project", {}).get("name"),
            })
        return items


def make_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    control=None,
) -> ThreadingHTTPServer:
    handler = partial(RequirementHandler, directory=str(WEB_DIR))
    RequirementHandler.output_dir = Path(output_dir)
    RequirementHandler.db_path = Path(db_path)
    RequirementHandler.control = control
    return ThreadingHTTPServer((host, port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Gereksinim → prompt hattı servisi")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    server = make_server(args.host, args.port)
    print(f"Requirement Service çalışıyor: http://{args.host}:{args.port}/requirements.html")
    print(f"Üretilen prompt dosyaları: {DEFAULT_OUTPUT_DIR}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nKapatılıyor...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
