"""
Master Agent tests
Responsible: ...
"""
import sys
import os

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'master-agent')))

from master_agent import (  # noqa: E402
    CATEGORIES,
    InvalidRequirementError,
    InvalidStateError,
    MasterAgent,
)


class FakeLLM:
    """Ollama gerektirmeyen sahte LLM."""

    def generate(self, prompt):
        return "{}"


class FakeDB:
    """DatabaseInterface'i karşılayan sahte DB."""

    def __init__(self):
        self.saved = []

    def save_requirement(self, text):
        self.saved.append(text)
        return len(self.saved)  # int dönse bile ajan str'e çevirmeli


class BrokenDB:
    def save_requirement(self, text):
        raise RuntimeError("DB çöktü")


@pytest.fixture
def db():
    return FakeDB()


@pytest.fixture
def agent(db):
    return MasterAgent(llm_client=FakeLLM(), db=db, config={"MIN_REQUIREMENT_LENGTH": 10})


def test_master_agent_initialization(agent):
    """Can the Master Agent be initialized?"""
    assert agent.state == "idle"


def test_valid_requirement_saved_cleaned(agent, db):
    req_id = agent.receive_requirement("  Online   kütüphane \n sistemi geliştir  ")
    assert req_id == "1"
    assert isinstance(req_id, str)
    assert db.saved == ["Online kütüphane sistemi geliştir"]
    assert agent.state == "planning"


@pytest.mark.parametrize("text", ["", "     ", "kısa", None, 123])
def test_invalid_requirement_rejected(agent, db, text):
    with pytest.raises(InvalidRequirementError):
        agent.receive_requirement(text)
    assert db.saved == []


def test_invalid_requirement_sets_error_state(agent):
    with pytest.raises(InvalidRequirementError):
        agent.receive_requirement("")
    assert agent.state == "error"


def test_db_failure_sets_error_state():
    agent = MasterAgent(FakeLLM(), BrokenDB(), {})
    with pytest.raises(RuntimeError):
        agent.receive_requirement("Online kütüphane sistemi geliştir")
    assert agent.state == "error"


def test_min_length_default_when_missing_in_config(db):
    agent = MasterAgent(FakeLLM(), db, {})
    with pytest.raises(InvalidRequirementError):
        agent.receive_requirement("a" * 9)
    assert agent.receive_requirement("a" * 10) == "1"


def test_min_length_read_from_config(db):
    agent = MasterAgent(FakeLLM(), db, {"MIN_REQUIREMENT_LENGTH": 3})
    assert agent.receive_requirement("abc") == "1"


def test_invalid_state_cannot_be_set(agent):
    with pytest.raises(InvalidStateError):
        agent.state = "flying"
    with pytest.raises(InvalidStateError):
        agent._set_state("bogus")
    assert agent.state == "idle"


def test_categories():
    assert set(CATEGORIES) == {"frontend", "backend", "database", "testing", "integration"}
    assert len(CATEGORIES) == 5


def test_dispatch_send_ve_agents_enjekte_edilir(agent):
    """S2-05: MasterAgent'a verilen send/agents dispatcher'a iletilir."""
    gonderilen = []
    agent.send = lambda ajan, payload: gonderilen.append(ajan) or True
    agent.agents = lambda: [{"agent_id": "fe-1", "category": "frontend", "status": "online",
                             "skills": {"coding": 80, "reasoning": 60, "context": 60}}]
    routes = agent.dispatch([{"category": "frontend", "title": "Form", "description": "x",
                              "weights": {"coding": 0.7, "reasoning": 0.2, "context": 0.1}}])
    assert gonderilen == ["fe-1"]
    assert routes[0]["send_status"] == "sent"
    assert agent.state == "done"