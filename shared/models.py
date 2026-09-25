"""
Common data models
Responsible: Mert
"""
from dataclasses import dataclass, field
from typing import Dict, Optional
from datetime import datetime


@dataclass
class AgentProfile:
    """Agent skill profile"""
    agent_id: str
    model_name: str
    skills: Dict[str, int]  # {"coding": 90, "reasoning": 85, "context": 95}
    status: str = "offline"  # offline, online, busy
    last_heartbeat: Optional[datetime] = None


@dataclass
class Task:
    """Task definition"""
    task_id: str
    task_type: str  # frontend, backend, database, testing, integration
    description: str
    requirements: Dict[str, int]  # {"coding": 80, "reasoning": 60}
    assigned_agent: Optional[str] = None
    status: str = "pending"  # pending, in_progress, done, failed
    created_at: datetime = field(default_factory=datetime.now)
