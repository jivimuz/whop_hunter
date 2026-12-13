"""Configuration loader with environment interpolation and secure secret handling."""

from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any

import yaml

ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")

SKILL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXAMPLE_CONFIG = SKILL_ROOT / "resources" / "config.example.yaml"
DEFAULT_USER_CONFIG = Path.home() / ".whop-hunter" / "config.yaml"


def _interpolate_env(value: Any) -> Any:
    """Recursively expand ${VAR:-default} placeholders without exposing secrets."""
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default_val = match.group(2) if match.group(2) is not None else ""
            return os.environ.get(var_name, default_val)

        return ENV_PATTERN.sub(_replace, value)
    if isinstance(value, list):
        return [_interpolate_env(item) for item in value]
    if isinstance(value, dict):
        return {k: _interpolate_env(v) for k, v in value.items()}
    return value


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _expand_path(path_str: str) -> str:
    return str(Path(os.path.expanduser(path_str)).resolve())


class Config:
    """Typed wrapper over Whop Hunter YAML configuration."""

    def __init__(self, data: dict[str, Any], config_path: Path | None = None) -> None:
        self._data = _interpolate_env(data)
        self.config_path = config_path

        # Expand filesystem paths
        storage = self._data.setdefault("storage", {})
        data_dir = _expand_path(storage.get("data_dir", "~/.whop-hunter"))
        storage["data_dir"] = data_dir
        storage["db_path"] = _expand_path(storage.get("db_path", f"{data_dir}/whop_hunter.db"))
        storage["workspace_dir"] = _expand_path(storage.get("workspace_dir", f"{data_dir}/workspaces"))
        storage["sources_dir"] = _expand_path(storage.get("sources_dir", f"{data_dir}/sources"))
        storage["log_file"] = _expand_path(storage.get("log_file", f"{data_dir}/whop_hunter.log"))
        storage["pid_file"] = _expand_path(storage.get("pid_file", f"{data_dir}/worker.pid"))

    @classmethod
    def ensure_user_config(cls, target_path: Path | None = None) -> Path | None:
        """Auto-initialize ~/.whop-hunter/config.yaml on first run for zero-setup one-command start."""
        dest = target_path or DEFAULT_USER_CONFIG
        if dest.exists() or not DEFAULT_EXAMPLE_CONFIG.exists():
            return dest if dest.exists() else None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(DEFAULT_EXAMPLE_CONFIG.read_bytes())
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
        return dest

    @classmethod
    def load(cls, config_path: str | Path | None = None, *, auto_init: bool = False) -> "Config":
        """Load configuration merging defaults with user/project config file."""
        base: dict[str, Any] = {}
        if DEFAULT_EXAMPLE_CONFIG.exists():
            with DEFAULT_EXAMPLE_CONFIG.open("r", encoding="utf-8") as fh:
                base = yaml.safe_load(fh) or {}

        candidate: Path | None = None
        if config_path:
            candidate = Path(os.path.expanduser(str(config_path)))
        elif os.environ.get("WHOP_HUNTER_CONFIG"):
            candidate = Path(os.path.expanduser(os.environ["WHOP_HUNTER_CONFIG"]))
        elif Path("./whop-hunter.yaml").exists():
            candidate = Path("./whop-hunter.yaml")
        elif DEFAULT_USER_CONFIG.exists():
            candidate = DEFAULT_USER_CONFIG
        elif auto_init and not os.environ.get("WHOP_HUNTER_DATA_DIR") and not os.environ.get("WHOP_HUNTER_DB"):
            candidate = cls.ensure_user_config(DEFAULT_USER_CONFIG)

        merged = base
        if candidate and candidate.exists():
            with candidate.open("r", encoding="utf-8") as fh:
                user_data = yaml.safe_load(fh) or {}
            merged = _deep_merge(base, user_data)

        # Allow direct DB override via env for isolated tests / multi-instance runs
        if os.environ.get("WHOP_HUNTER_DB"):
            merged.setdefault("storage", {})["db_path"] = os.environ["WHOP_HUNTER_DB"]
        if os.environ.get("WHOP_HUNTER_DATA_DIR"):
            data_dir = os.environ["WHOP_HUNTER_DATA_DIR"]
            merged.setdefault("storage", {})["data_dir"] = data_dir
            if "WHOP_HUNTER_DB" not in os.environ:
                merged["storage"]["db_path"] = str(Path(data_dir) / "whop_hunter.db")
            merged["storage"]["workspace_dir"] = str(Path(data_dir) / "workspaces")
            merged["storage"]["sources_dir"] = str(Path(data_dir) / "sources")
            merged["storage"]["log_file"] = str(Path(data_dir) / "whop_hunter.log")
            merged["storage"]["pid_file"] = str(Path(data_dir) / "worker.pid")

        return cls(merged, config_path=candidate)

    @property
    def raw(self) -> dict[str, Any]:
        return self._data

    def get(self, dotted_key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in dotted_key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def get_secret(self, env_var_name: str | None) -> str | None:
        """Read secret strictly from environment variables (never persisted to plaintext logs)."""
        if not env_var_name:
            return None
        val = os.environ.get(env_var_name, "").strip()
        return val or None

    def ensure_dirs(self) -> None:
        """Ensure runtime directories exist with safe owner-only permissions."""
        for key in ("storage.data_dir", "storage.workspace_dir", "storage.sources_dir"):
            p = Path(self.get(key))
            p.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass
        db_parent = Path(self.get("storage.db_path")).parent
        db_parent.mkdir(parents=True, exist_ok=True)
        log_parent = Path(self.get("storage.log_file")).parent
        log_parent.mkdir(parents=True, exist_ok=True)
        pid_parent = Path(self.get("storage.pid_file")).parent
        pid_parent.mkdir(parents=True, exist_ok=True)

    def redacted_summary(self) -> dict[str, Any]:
        """Return safe config summary with all credential fields redacted."""
        safe = copy.deepcopy(self._data)
        whop_env = safe.get("whop", {}).get("api_key_env", "WHOP_API_KEY")
        safe.setdefault("whop", {})["api_key_configured"] = bool(self.get_secret(whop_env))
        wh_secret_env = safe.get("whop", {}).get("webhook_secret_env", "WHOP_WEBHOOK_SECRET")
        safe["whop"]["webhook_secret_configured"] = bool(self.get_secret(wh_secret_env))
        for name, prov in safe.get("ai", {}).get("providers", {}).items():
            key_env = prov.get("api_key_env")
            prov["api_key_configured"] = bool(self.get_secret(key_env))
        return safe
