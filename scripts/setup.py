#!/usr/bin/env python3
"""Whop Hunter Setup & Environment Diagnostics Script.

Checks Python packages, FFmpeg/ffprobe, optional Whisper/OpenCV/yt-dlp adapters,
initializes ~/.whop-hunter/config.yaml and SQLite database, and validates Whop API
connectivity without exposing secrets.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from video_clipper import check_media_tools
from whop_hunter.config import Config, DEFAULT_EXAMPLE_CONFIG, DEFAULT_USER_CONFIG
from whop_hunter.integrations.whop_client import WhopAPIClient
from whop_hunter.storage import Storage


REQUIRED_MODULES = ("yaml", "httpx", "bs4", "jsonschema", "PIL")
OPTIONAL_MODULES = ("fastapi", "uvicorn", "cv2", "faster_whisper", "whisper", "scenedetect", "playwright")


def run_diagnostics(config: Config) -> dict[str, Any]:
    req_status = {}
    for mod in REQUIRED_MODULES:
        try:
            __import__(mod)
            req_status[mod] = True
        except ImportError:
            req_status[mod] = False

    opt_status = {}
    for mod in OPTIONAL_MODULES:
        try:
            __import__(mod)
            opt_status[mod] = True
        except ImportError:
            opt_status[mod] = False

    media = check_media_tools()
    integration_mode = str(config.get("whop.integration_mode", "chrome_mcp")).lower()
    whop_health = (
        {
            "connected": True,
            "mode": "chrome_mcp",
            "reason": "Using logged-in Chrome browser via Chrome MCP (no WHOP_API_KEY required)",
        }
        if integration_mode == "chrome_mcp"
        else WhopAPIClient.from_config(config).check_health()
    )

    storage = Storage(config.get("storage.db_path"))
    ws = storage.get_worker_state()

    ready = all(req_status.values()) and bool(media.get("ffmpeg")) and bool(media.get("ffprobe"))
    return {
        "ready": ready,
        "python_version": sys.version.split()[0],
        "integration_mode": integration_mode,
        "chrome_mcp_enabled": bool(config.get("chrome_mcp.enabled", True)),
        "required_python_modules": req_status,
        "optional_python_modules": opt_status,
        "media_tools": media,
        "whop_api": whop_health,
        "storage": {
            "db_path": config.get("storage.db_path"),
            "workspace_dir": config.get("storage.workspace_dir"),
            "worker_status": ws.get("status"),
        },
        "config_redacted": config.redacted_summary(),
    }


def init_user_config(target_path: Path, force: bool = False) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists() and not force:
        return target_path
    shutil.copyfile(DEFAULT_EXAMPLE_CONFIG, target_path)
    try:
        os.chmod(target_path, 0o600)
    except OSError:
        pass
    return target_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Whop Hunter — Environment Setup & Diagnostics")
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--init-config", action="store_true", help="Copy config.example.yaml to ~/.whop-hunter/config.yaml")
    parser.add_argument("--force", action="store_true", help="Overwrite existing config when using --init-config")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    args = parser.parse_args(argv)

    if args.init_config:
        dest = Path(os.path.expanduser(args.config)) if args.config else DEFAULT_USER_CONFIG
        written = init_user_config(dest, force=args.force)
        if not args.as_json:
            print(f"Initialized config at: {written}")

    cfg = Config.load(args.config)
    cfg.ensure_dirs()
    diag = run_diagnostics(cfg)

    if args.as_json:
        print(json.dumps(diag, indent=2))
    else:
        print(f"Whop Hunter Setup Diagnostics | Ready: {diag['ready']}")
        print(f"  Python:   {diag['python_version']}")
        print(f"  Mode:     {diag['integration_mode']} (Chrome MCP enabled={diag['chrome_mcp_enabled']})")
        print(f"  FFmpeg:   {diag['media_tools']['ffmpeg'] or 'MISSING (install ffmpeg)'}")
        print(f"  FFprobe:  {diag['media_tools']['ffprobe'] or 'MISSING (install ffmpeg)'}")
        print(f"  Database: {diag['storage']['db_path']}")
        print(f"  Whop:     {diag['whop_api'].get('reason', 'ok')}")
        missing_req = [k for k, ok in diag["required_python_modules"].items() if not ok]
        if missing_req:
            print(f"  Missing required Python packages: {', '.join(missing_req)}")
    return 0 if diag["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
