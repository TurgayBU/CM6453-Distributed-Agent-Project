import json

import pytest

from prompts import build_prompt
from task_breakdown import _dogrula, break_down


class SahteLLM:
    """Ollama yerine geçen sahte istemci. Sıradaki cevapları tek tek döndürür."""

    def __init__(self, cevaplar):
        self.cevaplar = list(cevaplar)
        self.cagri_sayisi = 0

    def generate(self, prompt):
        self.cagri_sayisi += 1
        return self.cevaplar.pop(0)


GECERLI = json.dumps({"tasks": [
    {
        "category": "frontend",
        "title": "Arayüz",
        "description": "x",
        "priority": 1,
        "weights": {"coding": 0.7, "reasoning": 0.2, "context": 0.1},
    },
    {
        "category": "backend",
        "title": "API",
        "description": "x",
        "priority": 2,
        "weights": {"coding": 0.4, "reasoning": 0.5, "context": 0.1},
    },
    {
        "category": "database",
        "title": "Şema",
        "description": "x",
        "priority": 3,
        "weights": {"coding": 0.2, "reasoning": 0.6, "context": 0.2},
    },
    {
        "category": "testing",
        "title": "Testler",
        "description": "x",
        "priority": 4,
        "weights": {"coding": 0.3, "reasoning": 0.5, "context": 0.2},
    },
]})


def test_gecerli_cevap():
    llm = SahteLLM([GECERLI])
    tasks = break_down(llm, "Kütüphane sistemi")
    assert len(tasks) == 5  # S4-02: LLM'in 4 görevi + integration
    assert tasks[-1]["category"] == "integration"
    for t in tasks:
        assert "weights" in t
        assert isinstance(t["weights"], dict)
        assert abs(sum(t["weights"].values()) - 1.0) <= 0.02


def test_markdown_isaretli_cevap():
    llm = SahteLLM(["```json\n" + GECERLI + "\n```"])
    tasks = break_down(llm, "Kütüphane sistemi")
    assert len(tasks) == 5  # S4-02: LLM'in 4 görevi + integration
    assert tasks[-1]["category"] == "integration"


def test_bozuk_json_sonra_duzgun():
    llm = SahteLLM(["bu json degil", GECERLI])
    tasks = break_down(llm, "Kütüphane sistemi")
    assert len(tasks) == 5  # S4-02: LLM'in 4 görevi + integration
    assert tasks[-1]["category"] == "integration"
    assert llm.cagri_sayisi == 2


def test_eksik_kategori_hata_verir():
    eksik = json.dumps({"tasks": [
        {"category": "frontend", "title": "Arayüz"},
    ]})
    llm = SahteLLM([eksik, eksik, eksik])
    with pytest.raises(ValueError):
        break_down(llm, "Kütüphane sistemi")


# --- S2-03 Yetenek Ağırlıkları (Capability Weights) Testleri ---


def test_dogrula_gecerli_durum():
    """Geçerli yetenek ağırlıklarına sahip görev listesi doğrulamadan geçer."""
    tasks = json.loads(GECERLI)["tasks"]
    assert _dogrula(tasks) is True


def test_dogrula_eksik_alan():
    """Alt görevlerden birinde veya hepsinde yetenek ağırlıkları alanı eksikse geçersiz sayılır."""
    tasks = [
        {"category": "frontend", "title": "Arayüz", "priority": 1},  # weights yok
        {"category": "backend", "title": "API", "priority": 2, "weights": {"coding": 0.5, "reasoning": 0.5}},
        {"category": "database", "title": "Şema", "priority": 3, "weights": {"coding": 0.2, "reasoning": 0.8}},
        {"category": "testing", "title": "Testler", "priority": 4, "weights": {"coding": 0.3, "reasoning": 0.7}},
    ]
    assert _dogrula(tasks) is False


def test_eksik_agirlik_alani_break_down_hata_verir():
    """LLM ağırlık alanı eksik JSON döndürdüğünde break_down yeniden dener ve hata fırlatır."""
    eksik = json.dumps({"tasks": [
        {"category": "frontend", "title": "Arayüz", "priority": 1},
        {"category": "backend", "title": "API", "priority": 2},
        {"category": "database", "title": "Şema", "priority": 3},
        {"category": "testing", "title": "Testler", "priority": 4},
    ]})
    llm = SahteLLM([eksik, eksik, eksik])
    with pytest.raises(ValueError):
        break_down(llm, "Kütüphane sistemi")


def test_dogrula_toplami_yanlis_agirlik():
    """Ağırlıklar toplamı 1 olmayan alt görevler (tolerans dışı) geçersiz sayılır."""
    # Toplam 0.8 (1'den küçük)
    tasks_kucuk = [
        {"category": "frontend", "title": "Arayüz", "priority": 1, "weights": {"coding": 0.5, "reasoning": 0.2, "context": 0.1}},
        {"category": "backend", "title": "API", "priority": 2, "weights": {"coding": 0.5, "reasoning": 0.5}},
        {"category": "database", "title": "Şema", "priority": 3, "weights": {"coding": 0.2, "reasoning": 0.8}},
        {"category": "testing", "title": "Testler", "priority": 4, "weights": {"coding": 0.3, "reasoning": 0.7}},
    ]
    assert _dogrula(tasks_kucuk) is False

    # Toplam 1.5 (1'den büyük)
    tasks_buyuk = [
        {"category": "frontend", "title": "Arayüz", "priority": 1, "weights": {"coding": 0.5, "reasoning": 0.5, "context": 0.5}},
        {"category": "backend", "title": "API", "priority": 2, "weights": {"coding": 0.5, "reasoning": 0.5}},
        {"category": "database", "title": "Şema", "priority": 3, "weights": {"coding": 0.2, "reasoning": 0.8}},
        {"category": "testing", "title": "Testler", "priority": 4, "weights": {"coding": 0.3, "reasoning": 0.7}},
    ]
    assert _dogrula(tasks_buyuk) is False


def test_toplami_yanlis_agirlik_break_down_hata_verir():
    """LLM toplamı 1 olmayan ağırlık döndürdüğünde break_down hata fırlatır."""
    yanlis_toplam = json.dumps({"tasks": [
        {"category": "frontend", "title": "Arayüz", "priority": 1, "weights": {"coding": 0.5, "reasoning": 0.5, "context": 0.5}},
        {"category": "backend", "title": "API", "priority": 2, "weights": {"coding": 0.4, "reasoning": 0.5, "context": 0.1}},
        {"category": "database", "title": "Şema", "priority": 3, "weights": {"coding": 0.2, "reasoning": 0.6, "context": 0.2}},
        {"category": "testing", "title": "Testler", "priority": 4, "weights": {"coding": 0.3, "reasoning": 0.5, "context": 0.2}},
    ]})
    llm = SahteLLM([yanlis_toplam, yanlis_toplam, yanlis_toplam])
    with pytest.raises(ValueError):
        break_down(llm, "Kütüphane sistemi")


def test_dogrula_bilinmeyen_yetenek_adi():
    """coding, reasoning, context dışında bilinmeyen yetenek adı varsa geçersiz sayılır."""
    tasks = [
        {"category": "frontend", "title": "Arayüz", "priority": 1, "weights": {"coding": 0.7, "ui_design": 0.3}},
        {"category": "backend", "title": "API", "priority": 2, "weights": {"coding": 0.5, "reasoning": 0.5}},
        {"category": "database", "title": "Şema", "priority": 3, "weights": {"coding": 0.2, "reasoning": 0.8}},
        {"category": "testing", "title": "Testler", "priority": 4, "weights": {"coding": 0.3, "reasoning": 0.7}},
    ]
    assert _dogrula(tasks) is False


def test_bilinmeyen_yetenek_adi_break_down_hata_verir():
    """LLM bilinmeyen yetenek adı döndürdüğünde break_down hata fırlatır."""
    bilinmeyen = json.dumps({"tasks": [
        {"category": "frontend", "title": "Arayüz", "priority": 1, "weights": {"coding": 0.7, "unknown_skill": 0.3}},
        {"category": "backend", "title": "API", "priority": 2, "weights": {"coding": 0.4, "reasoning": 0.5, "context": 0.1}},
        {"category": "database", "title": "Şema", "priority": 3, "weights": {"coding": 0.2, "reasoning": 0.6, "context": 0.2}},
        {"category": "testing", "title": "Testler", "priority": 4, "weights": {"coding": 0.3, "reasoning": 0.5, "context": 0.2}},
    ]})
    llm = SahteLLM([bilinmeyen, bilinmeyen, bilinmeyen])
    with pytest.raises(ValueError):
        break_down(llm, "Kütüphane sistemi")


@pytest.mark.parametrize("gecersiz_deger", [
    {"coding": "0.7", "reasoning": "0.2", "context": "0.1"},  # string değer
    {"coding": True, "reasoning": False},  # boolean değer
    {"coding": -0.2, "reasoning": 1.2},  # negatif ve 1'den büyük
    {"coding": None, "reasoning": 1.0},  # None değer
    {},  # boş dict
    "coding: 0.7",  # dict olmayan değer
    [0.7, 0.2, 0.1],  # liste
])
def test_dogrula_sayi_olmayan_veya_gecersiz_agirlik(gecersiz_deger):
    """Ağırlıklar sayı değilse, dict değilse veya [0, 1] dışında ise geçersiz sayılır."""
    tasks = [
        {"category": "frontend", "title": "Arayüz", "priority": 1, "weights": gecersiz_deger},
        {"category": "backend", "title": "API", "priority": 2, "weights": {"coding": 0.5, "reasoning": 0.5}},
        {"category": "database", "title": "Şema", "priority": 3, "weights": {"coding": 0.2, "reasoning": 0.8}},
        {"category": "testing", "title": "Testler", "priority": 4, "weights": {"coding": 0.3, "reasoning": 0.7}},
    ]
    assert _dogrula(tasks) is False


def test_build_prompt_yetenek_agirliklarini_icerir():
    """build_prompt() çıktısı yetenek ağırlıklarını ve JSON şablonunda weights alanını içerir."""
    prompt = build_prompt("Kütüphane yönetim sistemi geliştir")
    assert "weights" in prompt
    assert "coding" in prompt
    assert "reasoning" in prompt
    assert "context" in prompt
    assert "frontend" in prompt
    assert "backend" in prompt