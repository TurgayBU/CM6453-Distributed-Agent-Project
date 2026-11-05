"""
Common configuration
Responsible: ...
"""

# Ollama settings
OLLAMA_HOST = "http://localhost:11434"
DEFAULT_MODEL = "llama3.2"

# Master Agent settings (S1-05)
MASTER_MODEL = "qwen3.5:4b"  # model değerlendirmesinde Master için önerilen (S2-02)
OLLAMA_THINK = False  # qwen3.5 düşünme modu kapalı; None verilirse Ollama varsayılanı kullanılır
OLLAMA_TIMEOUT = 120  # seconds, LLM isteği zaman aşımı
MIN_REQUIREMENT_LENGTH = 10  # karakter, temizlenmiş gereksinim için alt sınır

# Redis (task queue) settings
REDIS_HOST = "localhost"
REDIS_PORT = 6379
REDIS_DB = 0

# Agent settings
HEARTBEAT_INTERVAL = 30  # seconds
TASK_TIMEOUT = 900  # 15 minutes

# Task queue names
TASK_QUEUE = "task_queue"
RESULT_QUEUE = "result_queue"

# Database (S2-05: dağıtım sonuçları buraya yazılır)
from pathlib import Path as _Path

DB_PATH = _Path(__file__).resolve().parent.parent / "worker-agents" / "database-agent" / "db" / "agents.db"

# Worker agent adresleri (S2-05 / S2-08)
# Anahtar = agents tablosundaki agent_name, değer = ajanın agent_server.py adresi.
# Tek bilgisayarda demo için localhost; ekipte her ajan kendi bilgisayarında
# çalışacaksa localhost yerine o kişinin Tailscale IP'si yazılır
# (ör. "http://100.64.12.34:8101").
AGENT_ENDPOINTS = {
    "agent_melisa": "http://localhost:8101",  # frontend
    "agent_merve": "http://localhost:8102",   # backend
    "agent_esra": "http://localhost:8103",    # database
    "agent_okan": "http://localhost:8104",    # testing
}
DISPATCH_TIMEOUT = 10  # seconds, ajana görev gönderme zaman aşımı

# S3-07: görev bağımlılıkları. True ise bağımlı görev (ör. backend), bağımlı
# olduğu görev (ör. database) "done" olarak kaydedilmeden ajana gönderilmez.
ENFORCE_TASK_DEPENDENCIES = True
