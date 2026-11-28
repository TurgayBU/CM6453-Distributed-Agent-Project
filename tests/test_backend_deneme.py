"""backend_deneme.py: Master + database + backend, iki yazım biçimi (sahte modellerle)."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import test_parca_yapim as tp  # noqa: E402
import llm_client as _llm_client  # noqa: E402

REAL_USAGE = _llm_client.OllamaClient.usage

_spec = importlib.util.spec_from_file_location("backend_deneme", ROOT / "backend_deneme.py")
bd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bd)


class Fake:
    """Master isteklerine analiz, kod isteklerine not uygulaması parçaları döner."""
    def __init__(self, model, **_):
        self.model, self.calls = model, []

    def generate(self, prompt, json_mode=True):
        self.calls.append({"prompt_tokens": len(prompt) // 4, "output_tokens": 50, "prompt_seconds": 1.0,
                           "output_seconds": 5.0, "seconds": 6.0})
        if "Analyse ONLY the requirement" in prompt:
            return tp.NOTES_ANALYSIS
        if "Review the build plan" in prompt:
            return '{"missing": []}'
        if "Database Agent" in prompt:
            return tp.fenced("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                             "content TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);", "sql")
        if "The framework is ALREADY written" in prompt:
            return tp.FuncLLM().generate(prompt)
        raise AssertionError("beklenmeyen istek: " + prompt[:100])

    def usage(self):
        return REAL_USAGE(self)


def test_backend_denemesi_iki_bicim(tmp_path, monkeypatch):
    import pool_worker
    import llm_client
    monkeypatch.setattr(pool_worker, "find_ollama", lambda: ("http://x", [bd.config.MASTER_MODEL, "coder"]))
    monkeypatch.setattr(llm_client, "OllamaClient", Fake)
    monkeypatch.setattr(bd, "OUT_DIR", tmp_path / "projects" / "backend_deneme")
    assert bd.main(["--model", "coder", "--stil", "fonksiyon"]) == 0
    out = next((tmp_path / "projects" / "backend_deneme").iterdir())
    report = (out / "rapor.md").read_text(encoding="utf-8")
    assert "| fonksiyon | done |" in report and "3/3 | " in report and "✅" in report
    assert (out / "docs" / "00-contract.md").is_file() and (out / "app_fonksiyon.py").is_file()
    rows = json.loads((out / "sonuc.json").read_text(encoding="utf-8"))
    assert rows[0]["usage"]["calls"] == 3 and rows[0]["check"] is None
