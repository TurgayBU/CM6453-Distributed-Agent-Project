"""RAIF DGX ile plan üretimi (Sprint 5).

Plan, üniversitenin DGX Spark sunucusunda çalışan daha büyük bir modele yaptırılabilir:
raif_hazirla.py bir GPU job betiği üretir, iş /outputs/analiz.json yazar, sistem planı
o dosyadan kurar (CM_ANALYSIS_FILE).
"""
import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master-agent"))
sys.path.insert(0, str(ROOT / "shared"))

import build_plan  # noqa: E402
import raif_hazirla  # noqa: E402

REQ = "Kütüphane uygulaması: kitap ekle, listele, sil; üye ekle, listele"
ANALYSIS = json.dumps({"app_name": "Library", "entities": [
    {"name": "books", "singular": "book", "source": "kitap",
     "fields": [{"name": "title", "type": "TEXT", "required": True}]},
    {"name": "members", "singular": "member", "source": "üye",
     "fields": [{"name": "name", "type": "TEXT", "required": True}]}],
    "operations": [{"entity": "books", "action": "create", "source": "kitap ekle"},
                   {"entity": "books", "action": "delete", "source": "kitap ekle, listele, sil"},
                   {"entity": "members", "action": "create", "source": "üye ekle"}],
    "rules": []})


class SadeceInceleme:
    """Analiz dosyadan geldiği için model yalnızca gözden geçirme adımında çağrılmalı."""

    def __init__(self):
        self.prompts = []

    def generate(self, prompt, json_mode=True):
        self.prompts.append(prompt)
        return '{"missing": []}'


def test_hazir_analizden_plan_kurulur(tmp_path, monkeypatch):
    dosya = tmp_path / "analiz.json"
    dosya.write_text(ANALYSIS, encoding="utf-8")
    monkeypatch.setenv("CM_ANALYSIS_FILE", str(dosya))
    llm = SadeceInceleme()
    plan = build_plan.make_plan(llm, REQ)
    assert set(plan["contract"]["entities"][0]) >= {"name", "fields"}
    tables = {e["name"] for e in plan["contract"]["entities"]}
    assert tables == {"books", "members"}
    ops = {(e["entity"], e["action"]) for e in plan["contract"]["endpoints"]}
    assert ("books", "delete") in ops and ("members", "create") in ops
    assert not any("Analyse ONLY the requirement" in p for p in llm.prompts)   # analiz sorulmadı


def test_dosya_yoksa_master_kendi_modeliyle_planlar(monkeypatch):
    monkeypatch.setenv("CM_ANALYSIS_FILE", "/yok/olmayan.json")
    notlar = []
    assert build_plan._ready_analysis(notlar.append) is None
    assert notlar and "okunamadı" in notlar[0]


def test_uretilen_job_betigi_calisabilir_ve_dogru_model():
    kod = raif_hazirla.build(REQ, "qwen3:30b-a3b", 16384, 4000)
    ast.parse(kod)   # geçerli Python
    assert "document-ai-ollama:11434" in kod and "qwen3:30b-a3b" in kod
    assert "/outputs" in kod and REQ in kod
    assert build_plan.analysis_prompt(REQ)[:120] in kod   # Master'ın kendi yönergesi
    for yasak in ("pip install", "sudo", "/raif-models", "huggingface"):
        assert yasak not in kod, yasak   # job hiçbir şey kurmaz, paylaşılan modellere dokunmaz


@pytest.mark.parametrize("model", ["qwen3:8b", "qwen3:30b-a3b"])
def test_raifteki_modeller_secilebilir(model):
    assert f"MODEL = {model!r}" in raif_hazirla.build(REQ, model, 8192, 2000)


# --------------------------------------------------- Master uzak Ollama'da (DGX, SSH tüneli)
def test_master_ayri_ollama_adresi_kullanir(monkeypatch):
    """Plan DGX'teki modelle, kod yerel modelle: Master'ın adresi ayrı verilebilir."""
    import importlib

    monkeypatch.setenv("OLLAMA_MASTER_HOST", "localhost:11500")
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    import config as config_module
    config_module = importlib.reload(config_module)
    assert config_module.MASTER_OLLAMA_HOST == "http://localhost:11500"
    assert config_module.OLLAMA_HOST != config_module.MASTER_OLLAMA_HOST   # ajanlar yerelde kalır

    monkeypatch.delenv("OLLAMA_MASTER_HOST")
    config_module = importlib.reload(config_module)
    assert config_module.MASTER_OLLAMA_HOST == config_module.OLLAMA_HOST   # verilmezse aynı


def test_job_ciktiyi_json_a_zorlar():
    """Job 28: qwen3:30b-a3b think=False'u yok sayıp düz metin akıl yürüttü, JSON yarım kaldı."""
    kod = raif_hazirla.build(REQ, "qwen3:30b-a3b", 16384, 8000)
    assert '"format": "json"' in kod
    assert "/no_think" in kod
    assert "analiz_ham.txt" in kod   # geçersiz cevap analiz.json diye yazılmaz


def test_job_cevabi_dogru_ayiklar(tmp_path, monkeypatch):
    """Üretilen betik gerçekten çalıştırılır; Ollama isteği sahte bir cevapla değiştirilir."""
    import io
    import urllib.request
    kod = raif_hazirla.build(REQ, "qwen3:30b-a3b", 16384, 8000).replace('Path("/outputs")', repr(str(tmp_path)).join(("Path(", ")")))

    class Cevap(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    gonderilen = {}

    def sahte_urlopen(req, timeout=0):
        gonderilen.update(json.loads(req.data))
        return Cevap(json.dumps({"response": "<think>x</think>\n" + ANALYSIS,
                                 "done_reason": "stop", "eval_count": 10}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", sahte_urlopen)
    exec(compile(kod, "raif_plan_job.py", "exec"), {"__name__": "__main__"})
    assert gonderilen["format"] == "json" and gonderilen["prompt"].endswith("/no_think")
    assert json.loads((tmp_path / "analiz.json").read_text(encoding="utf-8"))["app_name"] == "Library"
    bilgi = json.loads((tmp_path / "analiz_bilgi.json").read_text(encoding="utf-8"))
    assert bilgi["valid_json"] is True
