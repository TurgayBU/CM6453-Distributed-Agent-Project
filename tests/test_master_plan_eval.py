"""Sprint 5: Master analiz ölçüm betiği (Ollama gerekmez)."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("master_plan_eval", ROOT / "model_eval" / "master_plan_eval.py")
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

GOOD = {
    "not": {"entities": [{"name": "notes", "source": "not", "fields": [{"name": "title", "type": "TEXT"}]},
                         # gereksinimde olmayan tablo (ölçümde qwen3.5 kopyaladı): sistem atar
                         {"name": "books", "source": "kitap", "fields": [{"name": "title", "type": "TEXT"}]}],
            "operations": [{"entity": "notes", "action": a} for a in ("list", "create", "delete")]
            + [{"entity": "books", "action": "create"}]},
    "randevu": {"entities": [{"name": "appointments", "fields": [{"name": "time", "type": "DATETIME"}]}],
                "operations": [{"entity": "appointments", "action": a} for a in ("list", "create", "delete")],
                "rules": [{"entity": "appointments", "action": "create", "rule": "No two at the same time", "source": "aynı saate iki randevu verilmesin",
                           "error": "Time is taken"}]},
}


class Fake:
    def generate(self, prompt, json_mode=True):
        for case in ev.CASES:
            if case["requirement"] in prompt:
                return json.dumps(GOOD.get(case["name"], {"entities": []}))
        raise AssertionError


def test_dogru_cevap_tam_puan_eksik_ve_uydurma_dusurur():
    rows = {r["case"]: r for r in ev.run_model("sahte", None, "", client=Fake())}
    assert rows["not"]["total"] == 100 and rows["randevu"]["total"] == 100
    assert rows["not"]["extra"] == 1 and "books" not in rows["not"]["found"]   # ham cevapta var, sistemde yok
    assert rows["kütüphane"]["valid"] is False and rows["kütüphane"]["total"] == 0
    # randevu kuralı yazılmazsa ve fazladan güncelleme uydurulursa puan düşer
    worse = dict(GOOD["randevu"], rules=[],
                 operations=GOOD["randevu"]["operations"] + [{"entity": "appointments", "action": "update"}])
    s = ev.score(ev.CASES[3], ev.build_plan.parse_analysis(json.dumps(worse)))
    assert s["extra"] == 1 and s["rule"] == 0 and s["total"] == 70
    text = ev.report(list(rows.values()))
    assert "| sahte | 50 |" in text
