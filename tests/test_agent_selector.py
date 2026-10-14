import pytest

from agent_selector import select_agent, score, CATEGORY_NEEDS


def test_kategoriye_uyan_ajan_secilir():
    assert select_agent("frontend")["name"] == "frontend-agent"
    assert select_agent("testing")["name"] == "testing-agent"


def test_en_yuksek_puanli_aday_secilir():
    profiller = [
        {"name": "backend-a", "category": "backend", "coding": 60, "reasoning": 60, "context": 60},
        {"name": "backend-b", "category": "backend", "coding": 90, "reasoning": 70, "context": 70},
    ]
    assert select_agent("backend", profiles=profiller)["name"] == "backend-b"


def test_aday_yoksa_hata():
    with pytest.raises(ValueError):
        select_agent("backend", profiles=[])


def test_puan_hesabi():
    p = {"coding": 80, "reasoning": 80, "context": 80}
    assert score(p, CATEGORY_NEEDS["backend"]) == 80