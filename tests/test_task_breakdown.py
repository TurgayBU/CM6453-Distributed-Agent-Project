import json

import pytest

from task_breakdown import break_down


class SahteLLM:
    """Ollama yerine geçen sahte istemci. Sıradaki cevapları tek tek döndürür."""

    def __init__(self, cevaplar):
        self.cevaplar = list(cevaplar)
        self.cagri_sayisi = 0

    def generate(self, prompt):
        self.cagri_sayisi += 1
        return self.cevaplar.pop(0)


GECERLI = json.dumps({"tasks": [
    {"category": "frontend", "title": "Arayüz", "description": "x", "priority": 1},
    {"category": "backend", "title": "API", "description": "x", "priority": 2},
    {"category": "database", "title": "Şema", "description": "x", "priority": 3},
    {"category": "testing", "title": "Testler", "description": "x", "priority": 4},
]})


def test_gecerli_cevap():
    llm = SahteLLM([GECERLI])
    tasks = break_down(llm, "Kütüphane sistemi")
    assert len(tasks) == 4


def test_markdown_isaretli_cevap():
    llm = SahteLLM(["```json\n" + GECERLI + "\n```"])
    tasks = break_down(llm, "Kütüphane sistemi")
    assert len(tasks) == 4


def test_bozuk_json_sonra_duzgun():
    llm = SahteLLM(["bu json degil", GECERLI])
    tasks = break_down(llm, "Kütüphane sistemi")
    assert len(tasks) == 4
    assert llm.cagri_sayisi == 2


def test_eksik_kategori_hata_verir():
    eksik = json.dumps({"tasks": [
        {"category": "frontend", "title": "Arayüz"},
    ]})
    llm = SahteLLM([eksik, eksik, eksik])
    with pytest.raises(ValueError):
        break_down(llm, "Kütüphane sistemi")