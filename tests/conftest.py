"""Puts src/ on sys.path (same import shape as the container) and isolates config per test."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from utils import llm_clients, telemetry  # noqa: E402
from utils.config_loader import Config  # noqa: E402

SYNTHETIC = ROOT / "data" / "raw" / "synthetic"

BASE_TEST_CONFIG = {
    "LLM": {"Provider": "Foundry-Anthropic"},
    "Anthropic": {"ApiKey": "test-key", "Resource": "test-resource"},
    "ServiceUrls": {"LiteLLMProxyUrl": "http://litellm.test.invalid"},
    "LiteLLMApiKey": "test-proxy-key",
    "LiteLLMModel": "qwen3.5",
    "ItemBank": {"Source": "json", "ItemsPath": str(SYNTHETIC / "items.json")},
    "Rubric": {"Path": str(ROOT / "configs" / "rubric.json")},
    "Library": {"Path": str(SYNTHETIC / "library.json")},
    "LabTable": {"Path": str(ROOT / "data" / "raw" / "lab_reference.json")},
    "Evaluation": {"ExpectedFindingsPath": str(SYNTHETIC / "expected_findings.json")},
    "LogDirectory": "logs",
    "Pipeline": {"DistractorHarm": True},  # the default is off; tests that need it off set it
}


def _deep_merge(base: dict, overlay: dict) -> dict:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Every test gets its own config.json via CONFIG_DIR and a fresh singleton. No real keys."""
    (tmp_path / "config.json").write_text(json.dumps(BASE_TEST_CONFIG), encoding="utf-8")
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    Config._instance = None
    llm_clients._build_anthropic_client.cache_clear()
    telemetry.reset()  # no sink or run leaks between tests
    yield tmp_path
    Config._instance = None
    llm_clients._build_anthropic_client.cache_clear()
    telemetry.reset()


@pytest.fixture
def set_config(isolated_config):
    """Overlay keys onto the test config: set_config({"AgentModels": {"x": "y"}})."""
    def _set(overlay: dict) -> None:
        (isolated_config / "config.json").write_text(
            json.dumps(_deep_merge(BASE_TEST_CONFIG, overlay)), encoding="utf-8")
        Config._instance = None
        llm_clients._build_anthropic_client.cache_clear()
    return _set


def load_json(name: str):
    return json.loads((SYNTHETIC / name).read_text(encoding="utf-8"))
