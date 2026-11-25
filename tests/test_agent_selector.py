import os
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_selector import (
    CATEGORY_NEEDS,
    SelectionResult,
    calculate_weighted_score,
    score,
    select_agent,
    select_fallback,
)
from shared.models import AgentProfile


@pytest.fixture
def sample_agents():
    """Trello S2-04 şartnamesindeki örnek ajan yetenek verileri."""
    return [
        {
            "agent_id": "Ajan A",
            "category": "backend",
            "status": "online",
            "skills": {"coding": 90, "reasoning": 85, "context": 95},
        },
        {
            "agent_id": "Ajan B",
            "category": "backend",
            "status": "online",
            "skills": {"coding": 75, "reasoning": 95, "context": 70},
        },
        {
            "agent_id": "Ajan C",
            "category": "backend",
            "status": "online",
            "skills": {"coding": 95, "reasoning": 70, "context": 80},
        },
    ]


def test_kategoriye_uyan_ajan_secilir():
    assert select_agent("frontend")["name"] == "frontend-agent"
    assert select_agent("testing")["name"] == "testing-agent"


def test_en_yuksek_puanli_aday_secilir():
    profiller = [
        {"name": "backend-a", "category": "backend", "status": "online", "coding": 60, "reasoning": 60, "context": 60},
        {"name": "backend-b", "category": "backend", "status": "online", "coding": 90, "reasoning": 70, "context": 70},
    ]
    assert select_agent("backend", profiles=profiller)["name"] == "backend-b"


def test_puan_hesabi():
    p = {"coding": 80, "reasoning": 80, "context": 80}
    assert score(p, CATEGORY_NEEDS["backend"]) == 80


# --- S2-04 Yeni Test Senaryoları ---

def test_1_coding_gorevi_coding_agirli_en_yuksek_ajan(sample_agents):
    """1. Coding görevi -> coding ağırlıklı (0.70) en yüksek skorlu Ajan A seçilir (90.0 vs C 89.0)."""
    res = select_agent("backend", task_type="coding", agents=sample_agents)
    assert res.agent_id == "Ajan A"
    assert res.score == 90.0
    assert "Ajan A seçildi" in res.reason


def test_2_reasoning_gorevi_reasoning_agirli_en_yuksek_ajan(sample_agents):
    """2. Reasoning görevi -> reasoning ağırlıklı (0.70) en yüksek skorlu Ajan B seçilir (88.25)."""
    res = select_agent("backend", task_type="reasoning", agents=sample_agents)
    assert res.agent_id == "Ajan B"
    assert res.score == 88.25
    assert "Ajan B seçildi" in res.reason


def test_3_context_gorevi_context_agirli_en_yuksek_ajan(sample_agents):
    """3. Context görevi -> context ağırlıklı (0.70) en yüksek skorlu Ajan A seçilir (92.75)."""
    res = select_agent("backend", task_type="context", agents=sample_agents)
    assert res.agent_id == "Ajan A"
    assert res.score == 92.75
    assert "Ajan A seçildi" in res.reason


def test_4_rol_uyumsuz_agent_elenir():
    """4. Görev kategorisiyle rolü uyuşmayan ajanlar elenir."""
    agents = [
        {"agent_id": "fe-1", "category": "frontend", "status": "online", "skills": {"coding": 99, "reasoning": 99, "context": 99}},
        {"agent_id": "be-1", "category": "backend", "status": "online", "skills": {"coding": 70, "reasoning": 70, "context": 70}},
    ]
    res = select_agent("backend", task_type="coding", agents=agents)
    assert res.agent_id == "be-1"


def test_5_durumu_uygun_olmayan_agent_elenir():
    """5. Durumu 'busy', 'offline' olanlar elenir; sadece 'online' olan seçilir."""
    agents = [
        {"agent_id": "agent-busy", "category": "backend", "status": "busy", "skills": {"coding": 99, "reasoning": 99, "context": 99}},
        {"agent_id": "agent-offline", "category": "backend", "status": "offline", "skills": {"coding": 99, "reasoning": 99, "context": 99}},
        {"agent_id": "agent-online", "category": "backend", "status": "online", "skills": {"coding": 70, "reasoning": 70, "context": 70}},
    ]
    res = select_agent("backend", task_type="coding", agents=agents)
    assert res.agent_id == "agent-online"


def test_6_hic_uygun_agent_yoksa_istisna_yok_none_doner():
    """6. Hiç uygun agent yoksa: istisna fırlatmaz, agent_id=None ve anlamlı reason döner."""
    res = select_agent("backend", agents=[])
    assert isinstance(res, SelectionResult)
    assert res.agent_id is None
    assert res.score == 0.0
    assert "uygun" in res.reason


def test_7_esit_skor_deterministik_sonuc():
    """7. Eşit skor durumunda agent_id alfabetik sırasına göre deterministik seçim yapılır."""
    agents = [
        {"agent_id": "agent-z", "category": "backend", "status": "online", "skills": {"coding": 80, "reasoning": 80, "context": 80}},
        {"agent_id": "agent-a", "category": "backend", "status": "online", "skills": {"coding": 80, "reasoning": 80, "context": 80}},
    ]
    res = select_agent("backend", task_type="coding", agents=agents)
    assert res.agent_id == "agent-a"


def test_8_eksik_veya_gecersiz_skor_guvenli_ele_alinir():
    """8. Eksik (None) veya geçersiz (<0, >100) skora sahip ajanlar elenir, sistem çökmez."""
    agents = [
        {"agent_id": "bad-1", "category": "backend", "status": "online", "skills": {"coding": None, "reasoning": 80, "context": 80}},
        {"agent_id": "bad-2", "category": "backend", "status": "online", "skills": {"coding": -10, "reasoning": 80, "context": 80}},
        {"agent_id": "bad-3", "category": "backend", "status": "online", "skills": {"coding": 120, "reasoning": 80, "context": 80}},
        {"agent_id": "bad-4", "category": "backend", "status": "online", "skills": {"coding": "not-number", "reasoning": 80, "context": 80}},
        {"agent_id": "good-1", "category": "backend", "status": "online", "skills": {"coding": 70, "reasoning": 70, "context": 70}},
    ]
    res = select_agent("backend", task_type="coding", agents=agents)
    assert res.agent_id == "good-1"


def test_9_agirliklar_config_ile_degisir():
    """9. Ağırlıklar config üzerinden değiştirildiğinde seçim sonucu ve hesaplama değişir."""
    # sample_agents: coding taskında varsayılanla A (90.0) > C (89.0).
    # Dominant ağırlığını 0.90, other'ları 0.05 yaparsak C (95*0.90 + 70*0.05 + 80*0.05 = 85.5 + 7.5 = 93.0)
    # A ise (90*0.90 + 85*0.05 + 95*0.05 = 81.0 + 9.0 = 90.0). C kazanır!
    custom_config = {"AGENT_SELECTION_WEIGHTS": {"dominant": 0.90, "other": 0.05}}
    agents = [
        {"agent_id": "A", "category": "backend", "status": "online", "skills": {"coding": 90, "reasoning": 85, "context": 95}},
        {"agent_id": "C", "category": "backend", "status": "online", "skills": {"coding": 95, "reasoning": 70, "context": 80}},
    ]
    res_default = select_agent("backend", task_type="coding", agents=agents)
    res_custom = select_agent("backend", task_type="coding", agents=agents, config=custom_config)

    assert res_default.agent_id == "A"
    assert res_custom.agent_id == "C"
    assert res_custom.score == 93.0


def test_agent_profile_nesnesi_destegi():
    """shared.models.AgentProfile dataclass nesneleri doğrudan select_agent'a verilebilir."""
    profile = AgentProfile(
        agent_id="agent-dataclass",
        model_name="qwen2.5-coder",
        skills={"coding": 92, "reasoning": 88, "context": 90},
        status="online",
    )
    res = select_agent("backend", task_type="coding", agents=[profile])
    assert res.agent_id == "agent-dataclass"


# --- S4-06: Yedek ajan seçimi (exclude ve select_fallback) ---

def test_select_agent_haric_tutma(sample_agents):
    res = select_agent("backend", task_type="coding", agents=sample_agents, exclude=["Ajan A"])
    assert res.agent_id == "Ajan C"


def test_select_fallback_ayni_kategoriyi_once_secer():
    agents = [
        {"agent_id": "agent_merve", "category": "backend", "status": "online",
         "skills": {"coding": 90, "reasoning": 80, "context": 80}},
        {"agent_id": "agent_be2", "category": "backend", "status": "online",
         "skills": {"coding": 70, "reasoning": 70, "context": 70}},
        {"agent_id": "agent_okan", "category": "testing", "status": "online",
         "skills": {"coding": 99, "reasoning": 99, "context": 99}},
    ]
    res = select_fallback("backend", agents=agents, exclude=["agent_merve"])
    assert res.agent_id == "agent_be2"


def test_select_fallback_kategori_disi_en_yuksek_puani_secer():
    agents = [
        {"agent_id": "agent_merve", "category": "backend", "status": "online",
         "skills": {"coding": 90, "reasoning": 80, "context": 80}},
        {"agent_id": "agent_melisa", "category": "frontend", "status": "online",
         "skills": {"coding": 72, "reasoning": 60, "context": 65}},
        {"agent_id": "agent_okan", "category": "testing", "status": "online",
         "skills": {"coding": 85, "reasoning": 80, "context": 75}},
        {"agent_id": "agent_esra", "category": "database", "status": "offline",
         "skills": {"coding": 99, "reasoning": 99, "context": 99}},
    ]
    res = select_fallback("backend", agents=agents, exclude=["agent_merve"])
    assert res.agent_id == "agent_okan"
    assert "kategori dışı" in res.reason


def test_select_fallback_allow_cross_false_ve_min_score():
    agents = [
        {"agent_id": "agent_merve", "category": "backend", "status": "online",
         "skills": {"coding": 90, "reasoning": 80, "context": 80}},
        {"agent_id": "agent_okan", "category": "testing", "status": "online",
         "skills": {"coding": 50, "reasoning": 50, "context": 50}},
    ]
    assert select_fallback("backend", agents=agents, exclude=["agent_merve"], allow_cross=False).agent_id is None
    assert select_fallback("backend", agents=agents, exclude=["agent_merve"], min_score=60).agent_id is None
    assert select_fallback("backend", agents=agents, exclude=["agent_merve", "agent_okan"]).agent_id is None