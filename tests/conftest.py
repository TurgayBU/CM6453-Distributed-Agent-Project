import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "master-agent"))

def pytest_addoption(parser):
    parser.addoption(
        "--run-integration", action="store_true", default=False, help="run integration tests (requires real Ollama)"
    )

def pytest_configure(config):
    config.addinivalue_line("markers", "integration: mark test to require real Ollama and --run-integration flag")

def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-integration"):
        # --run-integration verildiğinde skip yapma
        return
    skip_integration = pytest.mark.skip(reason="Gerçek Ollama bağlantısı testini çalıştırmak için --run-integration flag'i gereklidir")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)