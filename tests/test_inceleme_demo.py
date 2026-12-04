"""inceleme_demo.py: Code Review Agent demosu (S4-04 + Sprint 5 gerçek model denemesi).

Ollama gerekmez: sahte model, incelemede yorum yazmaz; düzeltme istenince sorunları
giderilmiş backend'i döndürür. Akış gerçek rollerle (review + backend) çalışır."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import inceleme_demo as demo  # noqa: E402

FIXED_POST = '''    def do_POST(self):
        try:
            return self._post()
        except (ValueError, sqlite3.Error) as exc:
            return self.send_json(400, {"error": str(exc)})

    def _post(self):
'''
FIXED_PUT = FIXED_POST.replace("do_POST", "do_PUT").replace("_post", "_put")


def fixed_app() -> str:
    code = demo.buggy_app()
    code = code.replace('''db().execute(f"SELECT * FROM books WHERE title LIKE '%{q}%'")''',
                        '''db().execute("SELECT * FROM books WHERE title LIKE ?", (f"%{q}%",))''')
    return code.replace("    def do_POST(self):\n", FIXED_POST, 1).replace(
        "    def do_PUT(self):\n", FIXED_PUT, 1)


class FakeLLM:
    def __init__(self, *args, **kwargs):
        self.calls = []

    def health_check(self):
        return True

    def generate(self, prompt, json_mode=True, **kwargs):
        self.calls.append("review" if json_mode else "fix")
        if json_mode:
            return '{"comments": []}'
        assert "CODE REVIEW (round 1)" in prompt and "SQL injection" in prompt
        return "```python\n" + fixed_app() + "```"


def test_starting_code_runs_but_has_three_serious_problems():
    review = demo.load("review_role_t", ROOT / "worker-agents" / "review-agent" / "role.py")
    found = review.blocking(review.static_review({"backend/app.py": demo.buggy_app()}))
    assert sorted(f.rule for f in found) == ["missing-error-handling", "missing-error-handling",
                                             "sql-injection"]
    assert review.blocking(review.static_review({"backend/app.py": fixed_app()})) == []


def test_demo_finds_sends_back_and_approves(tmp_path, monkeypatch, capsys):
    import llm_client
    fake = FakeLLM()
    monkeypatch.setattr(llm_client, "OllamaClient", lambda *a, **k: fake)
    assert demo.main(["--cikti", str(tmp_path)]) == 0
    assert fake.calls == ["review", "fix", "review"]
    out = next(tmp_path.iterdir())
    assert sorted(p.name for p in out.iterdir()) == [
        "ozet.md", "tur1_app.py", "tur1_inceleme.md", "tur2_app.py", "tur2_inceleme.md"]
    assert "❌ Düzeltme istendi" in (out / "tur1_inceleme.md").read_text(encoding="utf-8")
    assert "✅ Onaylandı" in (out / "tur2_inceleme.md").read_text(encoding="utf-8")
    summary = (out / "ozet.md").read_text(encoding="utf-8")
    assert "ciddi sorun kalmadı" in summary and "| 1 | 3 |" in summary and "| 2 | 0 |" in summary
    printed = capsys.readouterr().out
    assert "Arama sorgusu artık:" in printed and "LIKE ?" in printed
