"""Process-wide configuration singleton.

All runtime configuration is read through `config`; application code never reads
os.environ. The one exception is CONFIG_DIR, which tells this module where to look
(set by entrypoint.sh in containers, where config.json sits directly in that
directory instead of a configs/ subfolder).

Resolution walks up from this file looking for a `configs/` folder, so it works
from any cwd. configs/config.Dev.json, if present, is deep-merged over
configs/config.json. Files are JSONC-tolerant: standalone `//` comment lines are
stripped and a UTF-8 BOM is accepted.

`config` is a thin proxy that calls Config() on every access, so a test that
resets `Config._instance = None` gets a fresh load instead of a stale singleton.
Nothing is read at import time.
"""

import json
import logging
import os
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_MISSING = object()


def _strip_comments(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))


def _read_jsonc(path: Path) -> dict:
    return json.loads(_strip_comments(path.read_text(encoding="utf-8-sig")))


def _deep_merge(base: dict, overlay: dict) -> dict:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _find_config_dir() -> tuple[Path, Path]:
    """Return (directory holding config files, project base directory)."""
    override = os.environ.get("CONFIG_DIR")
    if override:
        return Path(override), Path(override)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "configs"
        if candidate.is_dir():
            return candidate, parent
    raise FileNotFoundError("No configs/ directory found above %s" % Path(__file__).resolve())


class Config:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                instance = super().__new__(cls)
                instance._load()
                cls._instance = instance
            return cls._instance

    def _load(self) -> None:
        self._dir, self.base_dir = _find_config_dir()
        main = self._dir / "config.json"
        if not main.is_file():
            raise FileNotFoundError(
                "%s not found. Copy config.json.example to config.json and fill in the values." % main
            )
        data = _read_jsonc(main)
        overlay = self._dir / "config.Dev.json"
        if overlay.is_file():
            data = _deep_merge(data, _read_jsonc(overlay))
            logger.info("Applied dev overlay %s", overlay)
        self._data = data

    def get(self, key: str, default=None):
        """Look up a value; ':' walks nested dict levels (e.g. 'Fallbacks:Enabled')."""
        node = self._data
        for part in key.split(":"):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def resolve_path(self, value: str) -> Path:
        """Resolve a config path relative to the project base directory."""
        path = Path(value)
        return path if path.is_absolute() else self.base_dir / path


class _ConfigProxy:
    def get(self, key: str, default=None):
        return Config().get(key, default)

    def resolve_path(self, value: str) -> Path:
        return Config().resolve_path(value)


config = _ConfigProxy()
