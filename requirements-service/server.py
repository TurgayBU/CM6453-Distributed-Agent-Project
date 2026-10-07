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

Üretilen her hat generated/<requirement_id>.json olarak saklanır.
Master Agent ileride bu dosyaları (veya API'yi) okuyup adımları sırayla çalıştırabilir.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SERVICE_DIR))

from prompt_builder import ProjectSpec, ValidationError, build_pipeline  # noqa: E402

PROJECT_ROOT = SERVICE_DIR.parent
WEB_DIR = PROJECT_ROOT / "web"
DEFAULT_OUTPUT_DIR = SERVICE_DIR / "generated"
MAX_BODY_BYTES = 1_000_000
ID_RE = re.compile(r"^req-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")


class RequirementHandler(SimpleHTTPRequestHandler):
    output_dir: Path = DEFAULT_OUTPUT_DIR

    # ---------- yardımcılar ----------
    def _send_json(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _cors(self) -> None:
        # index.html başka bir sunucudan (ör. Live Server) açılırsa da çalışsın
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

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
        if path == "/api/health":
            return self._send_json(HTTPStatus.OK, {"status": "ok"})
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
        if self.path.split("?", 1)[0].rstrip("/") != "/api/prompts":
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Bilinmeyen endpoint"})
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


def make_server(host: str = "127.0.0.1", port: int = 8000, output_dir: Path = DEFAULT_OUTPUT_DIR) -> ThreadingHTTPServer:
    handler = partial(RequirementHandler, directory=str(WEB_DIR))
    RequirementHandler.output_dir = Path(output_dir)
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
