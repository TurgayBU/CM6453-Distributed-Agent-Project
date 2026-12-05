"""RAIF DGX model ölçümü (raif_olc): iş betiği sahte bir Ollama'ya karşı gerçekten çalıştırılır."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "master-agent", ROOT / "tests"):
    sys.path.insert(0, str(p))

import raif_olc  # noqa: E402
import team_pool  # noqa: E402
from test_raif_task_job import FakeOllama, run_job  # noqa: E402


class SayOK:
    """Her soruya kısa bir cevap: puan düşük çıkar ama ölçüm uçtan uca çalışır."""
    def generate(self, prompt, json_mode=True):
        return "{}" if json_mode else "```python\ndef f():\n    return 1\n```"


def test_olcum_isi_dgx_gibi_calisir_ve_satir_yazar(tmp_path):
    fake = FakeOllama(SayOK())
    orig = fake.server.RequestHandlerClass.do_GET if hasattr(fake.server.RequestHandlerClass, "do_GET") else None

    def do_get(self):   # /api/tags: model yüklü
        data = json.dumps({"models": [{"name": "qwen3:30b-a3b"}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)
    fake.server.RequestHandlerClass.do_GET = do_get
    try:
        code = raif_olc.build("qwen3:30b-a3b", "cm_olc_t")
        proc, out = run_job(code, tmp_path, fake.url)
    finally:
        fake.server.shutdown()
    assert orig is None or orig
    result = json.loads((out / "cm_olc_t.json").read_text(encoding="utf-8"))
    assert result["status"] == "done", result.get("error") or proc.stdout[-2000:]
    row = result["row"]
    assert row["model"] == "qwen3:30b-a3b (no-think)"
    assert all(isinstance(row[k], (int, float)) for k in ("coding", "reasoning", "context"))
    # ham ChatML + boş düşünce bloğu (ajanlardaki gibi)
    assert fake.requests and all(r.get("raw") is True for r in fake.requests)


def test_olcum_sonuc_dosyasina_eklenir_ve_havuz_modeli_esler(tmp_path):
    path = tmp_path / "sonuc.json"
    path.write_text(json.dumps([{"model": "qwen2.5-coder:7b", "coding": 79, "reasoning": 73, "context": 73},
                                {"model": "qwen3:30b-a3b (no-think)", "coding": 1, "reasoning": 1, "context": 1}]),
                    encoding="utf-8")
    raif_olc.merge({"model": "qwen3:30b-a3b (no-think)", "coding": 88, "reasoning": 81, "context": 90}, path)
    pool = team_pool.TeamPool(model_scores=team_pool.load_model_scores(path))
    assert pool.is_measured("qwen3:30b-a3b")
    assert pool.skills_for("qwen3:30b-a3b") == {"coding": 88.0, "reasoning": 81.0, "context": 90.0}
    assert len(json.loads(path.read_text(encoding="utf-8"))) == 2


def test_olcumde_cevap_sinirli_ve_pencere_ajanlarla_ayni(tmp_path):
    """İş 48: sınırsız cevap + 4096 pencere -> Ollama durmadan yazdı, iş 20 dk'da bitmedi."""
    fake = FakeOllama(SayOK())

    def do_get(self):
        data = json.dumps({"models": [{"name": "qwen3:30b-a3b"}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)
    fake.server.RequestHandlerClass.do_GET = do_get
    try:
        proc, out = run_job(raif_olc.build("qwen3:30b-a3b", "cm_olc_s"), tmp_path, fake.url)
    finally:
        fake.server.shutdown()
    opts = [r["options"] for r in fake.requests]
    # kod sorularında cevap ```python ile başlatılır (ajanlardaki gibi), JSON sorularında başlatılmaz
    assert fake.fences.count("```python\n") == 6 and all(f in ("", "```python\n") for f in fake.fences)
    assert opts and all(o["num_predict"] == 3000 and o["num_ctx"] == 16384 for o in opts)
    assert "çağrı:" in proc.stdout and "zaman aşımı" not in proc.stdout
    result = json.loads((out / "cm_olc_s.json").read_text(encoding="utf-8"))
    assert len(result["coding_detail"]) == 6 and all("note" in d and "code" in d for d in result["coding_detail"])
    assert any(k.startswith("qwen3") and "coding" in k for k in result["answers"])
    folder = raif_olc.save_detail("qwen3:30b-a3b", result, tmp_path / "d")
    assert (folder / "kodlama_kontrolleri.json").exists() and len(list(folder.glob("*.txt"))) >= 6
