"""serbest_frontend.py: frontend'i tamamen modele yazdırma deneyi (gerçek model yerine sahte)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "master-agent", ROOT / "tests"):
    sys.path.insert(0, str(p))

import serbest_frontend  # noqa: E402
import test_parca_yapim as parca  # noqa: E402

PAGE = """```html
<!DOCTYPE html><html><head><title>Notes</title><style>body{font-family:sans-serif}</style></head>
<body><h1>Notes</h1><ul id="list"></ul>
<script>
const API_BASE = "http://localhost:9000";
async function load(){ const r = await fetch(API_BASE + "/api/notes"); }
async function add(c){ await fetch(API_BASE + "/api/notes", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({content:c})}); }
async function del(id){ await fetch(API_BASE + "/api/notes/" + id, {method:"DELETE"}); }
</script></body></html>
```"""


def test_serbest_sayfa_yazilir_ve_olculur(tmp_path, monkeypatch):
    plan = parca.notes_plan()
    project = tmp_path / "p1"
    (project / "backend").mkdir(parents=True)
    (project / "backend" / "app.py").write_text(
        parca.backend.scaffold.assemble(plan["contract"], None, "\n\n".join(parca.NOTE_FUNCS.values())),
        encoding="utf-8")
    (project / "plan.md").write_text("# Plan\n\nGereksinim: Not uygulaması\n", encoding="utf-8")
    prompts = []

    class FakeClient:
        def __init__(self, **kw):
            self.last_truncated = False

        def generate(self, prompt, json_mode=True, max_tokens=None):
            prompts.append(prompt)
            assert json_mode is False and max_tokens == 6000
            return PAGE

        def usage(self):
            return {"output_tokens": 300, "tokens_per_second": 15.0}
    import llm_client
    monkeypatch.setattr(llm_client, "OllamaClient", FakeClient)
    assert serbest_frontend.main([str(project)]) == 0
    assert "Not uygulaması" in prompts[0] and "- POST /api/notes" in prompts[0]
    assert "Design it entirely as you think is best" in prompts[0]
    page = (project / "frontend_serbest" / "index.html").read_text(encoding="utf-8")
    assert page.startswith("<!DOCTYPE html>") and "```" not in page
    report = (project / "frontend_serbest" / "rapor.md").read_text(encoding="utf-8")
    assert "Kontrol: geçti" in report and "(3/3)" in report
