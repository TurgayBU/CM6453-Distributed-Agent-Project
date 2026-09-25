"""
Data model tests
Responsible: ...
"""
import pytest
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from shared.models import AgentProfile, Task


def test_agent_profile_creation():
    """Can AgentProfile be created?"""
    agent = AgentProfile(
        agent_id="agent-1",
        model_name="llama3.2",
        skills={"coding": 80, "reasoning": 70}
    )
    assert agent.agent_id == "agent-1"
    assert agent.status == "offline"


def test_task_creation():
    """Can Task be created?"""
    task = Task(
        task_id="task-1",
        task_type="frontend",
        description="Login page",
        requirements={"coding": 80}
    )
    assert task.task_id == "task-1"
    assert task.status == "pending"
