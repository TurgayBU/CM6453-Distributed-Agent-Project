"""
Common configuration
Responsible: ...
"""

# Ollama settings
OLLAMA_HOST = "http://localhost:11434"
DEFAULT_MODEL = "llama3.2"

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
