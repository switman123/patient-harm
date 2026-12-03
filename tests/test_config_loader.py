"""config_loader: nested keys, defaults, dev overlay, JSONC comments and BOM."""

from utils.config_loader import Config, config


def test_nested_get_and_default():
    assert config.get("Anthropic:ApiKey") == "test-key"
    assert config.get("Anthropic:Missing", "fallback") == "fallback"
    assert config.get("NoSection:Key") is None


def test_dev_overlay_deep_merges_and_jsonc_is_tolerated(isolated_config):
    (isolated_config / "config.Dev.json").write_text(
        '﻿{\n  // dev overlay\n  "Anthropic": {"ApiKey": "dev-key"}\n}', encoding="utf-8")
    Config._instance = None
    assert config.get("Anthropic:ApiKey") == "dev-key"
    assert config.get("Anthropic:Resource") == "test-resource"


def test_resolve_path_is_relative_to_project_base(isolated_config):
    assert config.resolve_path("logs") == isolated_config / "logs"
