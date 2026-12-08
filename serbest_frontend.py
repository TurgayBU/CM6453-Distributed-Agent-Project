"""Deney: frontend'i tamamen modelin kararına bırakmak (Sprint 5).

Üretilmiş bir projenin backend'i ve sözleşmesiyle, modele sayfanın tamamını yazdırır: tasarım,
düzen, renkler, etkileşim modelin kararı. Tek koşul: sözleşmedeki endpoint'leri doğru çağırması.
Sonuç mevcut kontrollerle ölçülür ve iskeletin yaptığı sayfayla yan yana açılır.

    python3 serbest_frontend.py projects/13
    python3 serbest_frontend.py projects/13 --model qwen2.5-coder:7b --ac

Çıktı: <proje>/frontend_serbest/index.html ve rapor.md (mevcut frontend'e dokunulmaz).
--ac: backend'i (9000) başlatır, iki sayfayı http://localhost:9100 adresinde sunar:
    /            modelin serbest tasarımı
    /iskelet/    iskeletin (bizim kodun) tasarımı
"""
import argparse
import functools
import importlib.util
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for p in (ROOT, ROOT / "master-agent", ROOT / "worker-agents" / "common"):
    sys.path.insert(0, str(p))

from shared import config  # noqa: E402

API_BASE = "http://localhost:9000"
PAGE_PORT = 9100


def load_frontend_role():
    spec = importlib.util.spec_from_file_location(
        "frontend_role_serbest", ROOT / "worker-agents" / "frontend-agent" / "role.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def requirement_of(project: Path) -> str:
    text = (project / "plan.md").read_text(encoding="utf-8") if (project / "plan.md").exists() else ""
    m = re.search(r"^Gereksinim:\s*(.+)$", text, re.M)
    return m.group(1).strip() if m else ""


def build_prompt(requirement: str, contract_md: str, endpoints: list) -> str:
    listed = "\n".join(f"- {e['method']} {e['path']}" for e in endpoints)
    return f"""You are a senior frontend designer and developer.

Build the complete web interface for this application:
{requirement}

Design it entirely as you think is best, and make it AS BEAUTIFUL AS YOU POSSIBLY CAN: this
page should look like a polished, professional product, not a demo. Your design decisions are
yours: layout, colors, typography, spacing, navigation, interactions. Aim for things like:
- a clear visual identity: a harmonious color palette defined as CSS variables, a strong header
- sections or tabs for each kind of record, cards with soft shadows and rounded corners
- tasteful details: hover and focus states, smooth transitions, small icons as inline SVG
- friendly empty states ("No members yet"), success and error messages as toasts
- forms that are pleasant to fill in, buttons with clear primary/secondary styles
- linked records shown by name, not by id (look the name up in the loaded lists)
- works well on a phone too (responsive)
Every operation of the API must be usable from the page.

Technical rules (these are the only constraints):
1. One single HTML file. All CSS in <style>, all JavaScript in <script>. No external files,
   no CDN, no frameworks, no web fonts from the internet.
2. The backend runs at {API_BASE}. Define const API_BASE = "{API_BASE}"; and call it with
   fetch(API_BASE + path, {{method, headers: {{"Content-Type": "application/json"}}, body: JSON.stringify(data)}}).
3. Use exactly these endpoints:
{listed}
4. Error answers are JSON {{"error": "message"}} with status 400 or 404: show the message to the user.
5. After adding, updating or deleting, reload the affected list.

The API contract (request bodies, response shapes, error messages):

{contract_md}

Answer with the HTML file only, in one ```html block."""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Frontend'i tamamen modele yazdırma deneyi")
    ap.add_argument("proje", type=Path, help="üretilmiş proje klasörü, ör. projects/13")
    ap.add_argument("--model", default="qwen2.5-coder:7b")
    ap.add_argument("--cikti", type=int, default=6000, help="en fazla yazılacak token")
    ap.add_argument("--ac", action="store_true", help="backend'i başlat, iki sayfayı yan yana sun")
    args = ap.parse_args(argv)

    project = args.proje.resolve()
    app_file = project / "backend" / "app.py"
    if not app_file.exists():
        print(f"{app_file} yok")
        return 1
    out_dir = project / "frontend_serbest"
    out_dir.mkdir(exist_ok=True)
    page = out_dir / "index.html"

    if not page.exists() or not args.ac:
        role = load_frontend_role()
        app = app_file.read_text(encoding="utf-8")
        context = {"files": {"backend/app.py": app}}
        endpoints = role.backend_endpoints(context)
        contract_md = ""
        if (project / "docs" / "00-contract.md").exists():
            contract_md = (project / "docs" / "00-contract.md").read_text(encoding="utf-8")
        requirement = requirement_of(project)
        prompt = build_prompt(requirement, contract_md, endpoints)

        from llm_client import OllamaClient
        llm = OllamaClient(model=args.model, base_url=config.OLLAMA_HOST, timeout=1200,
                           think=getattr(config, "OLLAMA_THINK", None))
        print(f"{args.model} sayfayı yazıyor (tasarım tamamen modelin kararı)...")
        t0 = time.time()
        raw = llm.generate(prompt, json_mode=False, max_tokens=args.cikti)
        seconds = time.time() - t0
        m = re.search(r"```html\s*(.*?)(```|$)", raw, re.S | re.I)
        html = (m.group(1) if m else raw).strip()
        page.write_text(html, encoding="utf-8")
        check = role.validate(html, context)
        usage = llm.usage()
        d = check.details if check.ok else {}
        lines = [f"# Serbest frontend denemesi · {project.name}", "",
                 f"- Model: `{args.model}` · tasarım tamamen modelin kararı",
                 f"- Gereksinim: {requirement}",
                 f"- Süre: {seconds:.0f} sn · {usage.get('output_tokens')} token · "
                 f"{usage.get('tokens_per_second')} tok/sn"
                 + (" · **cevap sınırda kesildi**" if getattr(llm, "last_truncated", False) else ""),
                 f"- Kontrol: {'geçti' if check.ok else 'geçmedi: ' + check.reason}",
                 f"- Satır: {html.count(chr(10)) + 1}"]
        if check.ok:
            lines += [f"- Kullanılan endpoint'ler ({len(d['endpoints_used'])}/{len(endpoints)}): "
                      f"{', '.join(d['endpoints_used']) or '-'}",
                      f"- Kullanılmayan: {', '.join(d['endpoints_unused']) or '-'}",
                      f"- Dış kaynak: {', '.join(d['external_resources']) or 'yok'}"]
        report = "\n".join(lines) + "\n"
        (out_dir / "rapor.md").write_text(report, encoding="utf-8")
        print("\n" + report)

    if not args.ac:
        print("Görmek için: python3 serbest_frontend.py", args.proje, "--ac")
        return 0

    # backend + iki sayfa
    backend = subprocess.Popen([sys.executable, "app.py"], cwd=project / "backend")

    class Pages(SimpleHTTPRequestHandler):
        def translate_path(self, path):
            if path.startswith("/iskelet"):
                path = "/frontend" + path[len("/iskelet"):]
            else:
                path = "/frontend_serbest" + path
            return SimpleHTTPRequestHandler.translate_path(self, path)

        def log_message(self, *a):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", PAGE_PORT), functools.partial(Pages, directory=str(project)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Modelin tasarımı:   http://localhost:{PAGE_PORT}/")
    print(f"İskeletin tasarımı: http://localhost:{PAGE_PORT}/iskelet/")
    print("Durdurmak için Ctrl+C")
    webbrowser.open(f"http://localhost:{PAGE_PORT}/")
    try:
        while backend.poll() is None:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        backend.terminate()
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
