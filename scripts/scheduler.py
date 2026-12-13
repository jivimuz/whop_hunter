#!/usr/bin/env python3
"""Continuous Autonomous Worker Loop, Persistent Task Queue Scheduler, and Recovery Engine.

Execution cycle:
  AUTO-BOOTSTRAP -> DISCOVER -> FILTER & ANALYZE -> UNBLOCK SOURCES ->
  SELECT BEST CAMPAIGNS -> READ REQUIREMENTS -> EXECUTE TASKS (Video Clipping or Modular Executor) ->
  QUALITY CONTROL -> PREPARE SUBMISSION / CHECK APPROVAL POLICY -> MONITOR STATUS ->
  TRACK REVENUE -> SLEEP -> REPEAT CONTINUOUSLY

Features:
- Default one-command continuous autonomous mode (loops until paused/stopped)
- Resilient cycle error recovery (transient network/API failures never kill the loop)
- Watched local source folder (`~/.whop-hunter/sources`) with automatic task unblocking
- Persistent SQLite checkpoint/recovery across process restarts
- Optional in-process FastAPI dashboard and detached background daemon management
- Pause, resume, graceful stop, and emergency stop via persistent worker_state + PID tracking
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from campaign_analyzer import CampaignAnalyzer
from campaign_discovery import CampaignDiscoveryEngine
from revenue_tracker import RevenueTracker
from submission_manager import SubmissionManager
from video_clipper import VideoClippingEngine
from whop_hunter.ai_provider import AIProviderRouter
from whop_hunter.config import Config
from whop_hunter.storage import Storage, utc_now
from whop_hunter.task_executors import ModularTaskExecutor

logger = logging.getLogger("whop_hunter.scheduler")

VIDEO_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")
MAX_IN_MEMORY_CYCLE_HISTORY = 50


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_pid_file(pid_path: Path) -> int | None:
    if not pid_path.exists():
        return None
    try:
        raw = pid_path.read_text(encoding="utf-8").strip()
        return int(raw) if raw else None
    except (OSError, ValueError):
        return None


def _write_pid_file(pid_path: Path, pid: int) -> None:
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(f"{pid}\n", encoding="utf-8")


def _remove_pid_file(pid_path: Path, expected_pid: int | None = None) -> None:
    try:
        if not pid_path.exists():
            return
        if expected_pid is not None:
            current = _read_pid_file(pid_path)
            if current is not None and current != expected_pid:
                return
        pid_path.unlink(missing_ok=True)
    except OSError:
        pass


def get_background_worker_info(config: Config) -> dict[str, Any]:
    """Inspect PID file to report whether a background continuous worker is currently running."""
    pid_path = Path(config.get("storage.pid_file"))
    pid = _read_pid_file(pid_path)
    alive = _pid_is_alive(pid) if pid is not None else False
    if pid is not None and not alive:
        _remove_pid_file(pid_path, expected_pid=pid)
        pid = None
    return {
        "running": alive,
        "pid": pid,
        "pid_file": str(pid_path),
        "log_file": str(config.get("storage.log_file")),
    }


def start_background_worker(
    config: Config,
    *,
    cli_script: Path | None = None,
    config_path: str | None = None,
    with_dashboard: bool = True,
    no_public: bool = False,
    interval: float | None = None,
    discover_interval: float | None = None,
    source_dir: str | None = None,
) -> dict[str, Any]:
    """Spawn a detached continuous Whop Hunter worker process and return immediately."""
    existing = get_background_worker_info(config)
    if existing["running"]:
        return {
            "started": False,
            "already_running": True,
            **existing,
            "message": f"Whop Hunter worker is already running (PID {existing['pid']}).",
        }

    entry = cli_script or (SCRIPTS_DIR / "whop_hunter_cli.py")
    cmd = [sys.executable, str(entry)]
    if config_path:
        cmd.extend(["--config", str(config_path)])
    cmd.extend(["run", "--mode", "continuous", "--max-cycles", "0"])
    if with_dashboard:
        cmd.append("--dashboard")
    else:
        cmd.append("--no-dashboard")
    if no_public:
        cmd.append("--no-public")
    if interval is not None:
        cmd.extend(["--interval", str(interval)])
    if discover_interval is not None:
        cmd.extend(["--discover-interval", str(discover_interval)])
    if source_dir:
        cmd.extend(["--source-dir", str(source_dir)])

    log_path = Path(config.get("storage.log_file"))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path = Path(config.get("storage.pid_file"))

    with log_path.open("a", encoding="utf-8") as log_fh:
        log_fh.write(f"\n--- Whop Hunter background launch at {utc_now()} ---\n")
        log_fh.flush()
        proc = subprocess.Popen(
            cmd,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )

    _write_pid_file(pid_path, proc.pid)
    time.sleep(0.4)
    still_alive = proc.poll() is None

    host = str(config.get("dashboard.host", "127.0.0.1"))
    port = int(config.get("dashboard.port", 8787))
    return {
        "started": still_alive,
        "already_running": False,
        "pid": proc.pid,
        "pid_file": str(pid_path),
        "log_file": str(log_path),
        "dashboard_url": f"http://{host}:{port}" if with_dashboard else None,
        "command": " ".join(cmd),
    }


def stop_background_worker(config: Config, storage: Storage, *, emergency: bool = False) -> dict[str, Any]:
    """Update persistent worker_state and signal any running background worker process."""
    worker = AutonomousWorker(config, storage)
    state = worker.stop(emergency=emergency)
    info = get_background_worker_info(config)
    signaled = False
    if info["running"] and info["pid"]:
        sig = signal.SIGKILL if emergency else signal.SIGTERM
        try:
            os.kill(int(info["pid"]), sig)
            signaled = True
        except OSError:
            pass
        if emergency:
            _remove_pid_file(Path(config.get("storage.pid_file")), expected_pid=int(info["pid"]))
    return {
        "worker_state": state,
        "background_pid": info["pid"],
        "signal_sent": signaled,
    }


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _start_dashboard_thread(config: Config) -> tuple[threading.Thread | None, str | None]:
    """Start the optional FastAPI dashboard in a daemon thread if dependencies are available."""
    try:
        import uvicorn
        from dashboard.app import create_app
    except Exception as exc:
        logger.info("Dashboard auto-start skipped (optional fastapi/uvicorn unavailable): %s", exc)
        return None, None

    host = str(config.get("dashboard.host", "127.0.0.1"))
    port = int(config.get("dashboard.port", 8787))
    app = create_app(config)

    def _serve() -> None:
        try:
            uv_cfg = uvicorn.Config(app, host=host, port=port, log_level="warning")
            server = uvicorn.Server(uv_cfg)
            server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            server.run()
        except Exception as exc:
            logger.warning("Dashboard background server stopped: %s", exc)

    t = threading.Thread(target=_serve, name="whop-hunter-dashboard", daemon=True)
    t.start()
    url = f"http://{host}:{port}"
    logger.info("Live dashboard started at %s", url)
    return t, url


class AutonomousWorker:
    """Resumable autonomous campaign worker with bounded rate limits and safety controls."""

    def __init__(
        self,
        config: Config,
        storage: Storage,
        *,
        worker_id: str = "worker-main",
    ) -> None:
        self.config = config
        self.storage = storage
        self.worker_id = worker_id
        self.ai_router = AIProviderRouter(config)
        self.discovery = CampaignDiscoveryEngine(config, storage)
        self.analyzer = CampaignAnalyzer(config, storage, self.ai_router)
        self.clipper = VideoClippingEngine(config, self.ai_router)
        self.task_executor = ModularTaskExecutor(config, self.ai_router)
        self.submissions = SubmissionManager(config, storage, self.ai_router)
        self.revenue = RevenueTracker(config, storage)
        self._stop_requested = False

    # ------------------------------------------------------------------
    # Control Commands (pause / resume / stop / emergency_stop / status)
    # ------------------------------------------------------------------
    def pause(self) -> dict[str, Any]:
        state = self.storage.update_worker_state(status="paused")
        self.storage.log_activity("scheduler", "worker_paused", {"worker_id": self.worker_id})
        return state

    def resume(self) -> dict[str, Any]:
        state = self.storage.update_worker_state(status="running", last_error="")
        self.storage.log_activity("scheduler", "worker_resumed", {"worker_id": self.worker_id})
        return state

    def stop(self, emergency: bool = False) -> dict[str, Any]:
        self._stop_requested = True
        new_status = "emergency_stop" if emergency else "stopped"
        state = self.storage.update_worker_state(status=new_status, clear_current=True)
        self.storage.log_activity(
            "scheduler",
            "worker_emergency_stop" if emergency else "worker_stopped",
            {"worker_id": self.worker_id},
            level="WARNING" if emergency else "INFO",
        )
        return state

    def status(self) -> dict[str, Any]:
        ws = self.storage.get_worker_state()
        queued = len(self.storage.list_tasks(status="queued"))
        active = sum(
            len(self.storage.list_tasks(status=st))
            for st in ("analyzing", "producing", "qc_pending", "submitting")
        )
        paused_tasks = len(self.storage.list_tasks(status="paused"))
        waiting_approval = len(self.storage.list_tasks(status="ready_for_approval"))
        completed = len(self.storage.list_tasks(status="completed"))
        failed = len(self.storage.list_tasks(status="failed"))
        return {
            "worker_state": ws,
            "daemon": get_background_worker_info(self.config),
            "queue_counts": {
                "queued": queued,
                "active": active,
                "paused": paused_tasks,
                "ready_for_approval": waiting_approval,
                "completed": completed,
                "failed": failed,
            },
            "campaigns_total": len(self.storage.list_campaigns(limit=500)),
            "campaigns_eligible": len(self.storage.list_campaigns(eligible_only=True, limit=500)),
            "submissions_summary": self.submissions.monitor_summary(),
        }

    # ------------------------------------------------------------------
    # Source Auto-Matching & Unblocking
    # ------------------------------------------------------------------
    def _find_local_source(self, campaign: dict[str, Any]) -> str | None:
        """Resolve an authorized local video file from campaign metadata or watched sources_dir."""
        for mat in campaign.get("source_materials") or []:
            lp = mat.get("local_path")
            if lp and Path(lp).exists():
                return str(Path(lp).resolve())

        sources_dir_str = self.config.get("storage.sources_dir")
        if not sources_dir_str:
            return None
        sources_dir = Path(sources_dir_str)
        if not sources_dir.exists() or not sources_dir.is_dir():
            return None

        ext_id = str(campaign.get("external_id") or "").strip().lower()
        cid_token = f"campaign_{campaign.get('id')}"
        cid_dash = f"campaign-{campaign.get('id')}"
        name_slug = _slugify(str(campaign.get("name") or ""))

        # 1. Check dedicated subfolder matching external_id or campaign_<id>
        for sub_name in (ext_id, cid_token, cid_dash, name_slug):
            if not sub_name:
                continue
            sub_dir = sources_dir / sub_name
            if sub_dir.is_dir():
                for f in sorted(sub_dir.iterdir()):
                    if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS:
                        return str(f.resolve())

        # 2. Check top-level video files whose filename contains campaign ID, external_id, or slug
        match_tokens = [tok for tok in (ext_id, cid_token, cid_dash) if tok]
        if name_slug and len(name_slug) >= 6:
            match_tokens.append(name_slug)

        for f in sorted(sources_dir.iterdir()):
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            stem_lower = f.stem.lower()
            stem_slug = _slugify(f.stem)
            for tok in match_tokens:
                if tok in stem_lower or tok in stem_slug:
                    return str(f.resolve())
        return None

    def resume_unblocked_source_tasks(self) -> list[int]:
        """Automatically resume paused video tasks when authorized footage appears in sources_dir."""
        unblocked: list[int] = []
        paused_tasks = self.storage.list_tasks(status="paused", limit=100)
        for task in paused_tasks:
            if task.get("checkpoint_step") != "awaiting_source_material":
                continue
            campaign = self.storage.get_campaign(int(task["campaign_id"]))
            if not campaign:
                continue
            resolved = self._find_local_source(campaign)
            if not resolved:
                continue
            cp = dict(task.get("checkpoint") or {})
            cp["source_video"] = resolved
            cp["needs_source_material"] = False
            self.storage.update_task_checkpoint(
                int(task["id"]),
                status="queued",
                checkpoint_step="producing",
                checkpoint=cp,
                last_error=None,
            )
            self.storage.log_activity(
                "scheduler",
                "task_source_unblocked",
                {"task_id": task["id"], "campaign_id": campaign["id"], "source_video": resolved},
            )
            unblocked.append(int(task["id"]))
        return unblocked

    # ------------------------------------------------------------------
    # Campaign Selection & Task Enqueuing
    # ------------------------------------------------------------------
    def enqueue_best_campaign(self) -> dict[str, Any] | None:
        """Select the highest-scoring eligible campaign not currently busy, paused, failed, or completed.

        Prioritizes immediately executable campaigns (non-video tasks or video campaigns with
        local source footage already available) ahead of video campaigns waiting for source footage.
        """
        eligible = self.storage.list_campaigns(status="active", eligible_only=True, limit=100)
        if not eligible:
            return None

        existing_tasks = self.storage.list_tasks(limit=500)
        busy_or_done = {
            t["campaign_id"]
            for t in existing_tasks
            if t["status"]
            in (
                "queued",
                "analyzing",
                "producing",
                "qc_pending",
                "paused",
                "ready_for_approval",
                "submitting",
                "completed",
                "failed",
            )
        }

        ready_now: list[dict[str, Any]] = []
        needs_source: list[dict[str, Any]] = []
        for camp in eligible:
            if camp["id"] in busy_or_done:
                continue
            task_type = camp.get("task_type") or "unclassified"
            if task_type in ("unclassified", "unsupported"):
                continue
            if task_type == "video_clipping" and not self._find_local_source(camp):
                needs_source.append(camp)
            else:
                ready_now.append(camp)

        candidates = ready_now + needs_source
        if not candidates:
            return None

        camp = candidates[0]
        task_type = camp.get("task_type") or "unclassified"
        tid = self.storage.create_task(
            campaign_id=int(camp["id"]),
            task_type=task_type,
            priority=float(camp.get("score") or 0.0),
            max_retries=int(self.config.get("worker.max_retries", 3)),
        )
        self.storage.log_activity(
            "scheduler",
            "task_enqueued",
            {"task_id": tid, "campaign_id": camp["id"], "name": camp["name"], "score": camp.get("score")},
        )
        return self.storage.get_task(tid)

    # ------------------------------------------------------------------
    # Resumable Single-Task Execution Engine
    # ------------------------------------------------------------------
    def execute_task(
        self,
        task_id: int,
        *,
        source_video: str | Path | None = None,
        transcript_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Execute or resume a single task from its last committed SQLite checkpoint."""
        task = self.storage.get_task(task_id)
        if not task:
            raise ValueError(f"Task {task_id} not found")
        campaign = self.storage.get_campaign(int(task["campaign_id"]))
        if not campaign:
            raise ValueError(f"Campaign {task['campaign_id']} not found")

        self.storage.update_worker_state(
            current_campaign_id=campaign["id"],
            current_task_id=task_id,
            heartbeat=True,
        )

        workspace_dir = Path(self.config.get("storage.workspace_dir")) / f"campaign_{campaign['id']}_task_{task_id}"
        workspace_dir.mkdir(parents=True, exist_ok=True)
        cp = dict(task.get("checkpoint") or {})

        try:
            # Checkpoint 1: Requirements & Source Resolution
            if task["checkpoint_step"] in ("init", "analyzing"):
                self.storage.update_task_checkpoint(
                    task_id,
                    status="analyzing",
                    checkpoint_step="analyzing",
                    worker_id=self.worker_id,
                    checkpoint={"workspace_dir": str(workspace_dir)},
                )
                cp["workspace_dir"] = str(workspace_dir)
                if source_video:
                    cp["source_video"] = str(Path(source_video).resolve())
                if transcript_path:
                    cp["transcript_path"] = str(Path(transcript_path).resolve())
                self.storage.update_task_checkpoint(
                    task_id,
                    status="producing",
                    checkpoint_step="producing",
                    checkpoint=cp,
                )
            elif source_video or transcript_path:
                if source_video:
                    cp["source_video"] = str(Path(source_video).resolve())
                if transcript_path:
                    cp["transcript_path"] = str(Path(transcript_path).resolve())
                self.storage.update_task_checkpoint(task_id, checkpoint=cp)

            # Reload task after checkpoint advance
            task = self.storage.get_task(task_id) or task
            cp = dict(task.get("checkpoint") or {})

            # Checkpoint 2: Production & QC
            deliverable_ids: list[int] = list(cp.get("deliverable_ids") or [])
            if task["checkpoint_step"] in ("producing", "qc_pending") and not deliverable_ids:
                if task["task_type"] == "video_clipping":
                    resolved_source = cp.get("source_video") or self._find_local_source(campaign)
                    if not resolved_source:
                        sources_dir = self.config.get("storage.sources_dir", "~/.whop-hunter/sources")
                        note = (
                            "Campaign requires authorized source video (join campaign on Content Rewards, "
                            f"drop footage into '{sources_dir}' named with campaign ID/slug, "
                            "or supply `--source <video_path>` to resume)."
                        )
                        self.storage.update_task_checkpoint(
                            task_id,
                            status="paused",
                            checkpoint_step="awaiting_source_material",
                            checkpoint={"needs_source_material": True, "campaign_url": campaign["url"]},
                            last_error=note,
                        )
                        self.storage.update_worker_state(clear_current=True)
                        return {"task_id": task_id, "campaign_id": campaign["id"], "status": "paused", "reason": note}

                    req_fmt = campaign.get("required_format") or {}
                    manifest = self.clipper.produce_clips(
                        resolved_source,
                        workspace_dir / "clips",
                        transcript_path=cp.get("transcript_path"),
                        campaign_brief=campaign.get("description", ""),
                        min_duration_sec=req_fmt.get("min_duration_sec"),
                        max_duration_sec=req_fmt.get("max_duration_sec"),
                    )
                    for clip in manifest["clips"]:
                        did = self.storage.record_deliverable(
                            campaign_id=int(campaign["id"]),
                            task_id=task_id,
                            deliverable_type="video_clip_9_16",
                            file_path=clip["file_path"],
                            thumbnail_path=clip.get("thumbnail_path"),
                            subtitle_path=clip.get("subtitle_path"),
                            content_hash=clip["content_hash"],
                            metadata={"candidate": clip["candidate"]},
                            qc_passed=bool(clip["qc"]["passed"]),
                            qc_report=clip["qc"],
                            production_seconds=manifest["production_seconds"] / max(1, len(manifest["clips"])),
                        )
                        if clip["qc"]["passed"]:
                            deliverable_ids.append(did)
                else:
                    exec_res = self.task_executor.execute(campaign, task["task_type"], workspace_dir / "output")
                    if not exec_res["supported"]:
                        self.storage.update_task_checkpoint(
                            task_id,
                            status="failed",
                            checkpoint_step="unsupported",
                            last_error=exec_res["reason"],
                        )
                        self.storage.update_worker_state(clear_current=True)
                        return {"task_id": task_id, "campaign_id": campaign["id"], "status": "failed", "reason": exec_res["reason"]}

                    for item in exec_res["deliverables"]:
                        did = self.storage.record_deliverable(
                            campaign_id=int(campaign["id"]),
                            task_id=task_id,
                            deliverable_type=item["deliverable_type"],
                            file_path=item["file_path"],
                            thumbnail_path=item.get("thumbnail_path"),
                            content_hash=item["content_hash"],
                            metadata=item.get("metadata"),
                            qc_passed=bool(item.get("qc_passed", False)),
                            qc_report=item.get("qc_report"),
                            production_seconds=exec_res["production_seconds"],
                        )
                        if item.get("qc_passed"):
                            deliverable_ids.append(did)

                if not deliverable_ids:
                    raise RuntimeError("No deliverables passed Quality Control.")

                cp["deliverable_ids"] = deliverable_ids
                self.storage.update_task_checkpoint(
                    task_id,
                    status="qc_pending",
                    checkpoint_step="prepare_submission",
                    checkpoint=cp,
                )

            # Checkpoint 3: Prepare Submission Packages & Check Approval Policy
            platforms = campaign.get("required_platforms") or ["tiktok"]
            primary_platform = platforms[0]
            prepared_sub_ids: list[int] = list(cp.get("prepared_submission_ids") or [])
            if not prepared_sub_ids:
                for did in deliverable_ids:
                    prep = self.submissions.prepare_submission(
                        campaign_id=int(campaign["id"]),
                        deliverable_id=did,
                        platform=primary_platform,
                    )
                    if prep.get("prepared"):
                        prepared_sub_ids.append(int(prep["submission_id"]))
                cp["prepared_submission_ids"] = prepared_sub_ids

            # Pause cleanly at approval boundary before first public posting / external URL submission
            self.storage.update_task_checkpoint(
                task_id,
                status="ready_for_approval",
                checkpoint_step="awaiting_publish_approval",
                checkpoint=cp,
            )
            self.storage.update_worker_state(clear_current=True)
            self.storage.log_activity(
                "scheduler",
                "task_ready_for_approval",
                {
                    "task_id": task_id,
                    "campaign_id": campaign["id"],
                    "deliverable_ids": deliverable_ids,
                    "prepared_submission_ids": prepared_sub_ids,
                },
            )
            return {
                "task_id": task_id,
                "campaign_id": campaign["id"],
                "status": "ready_for_approval",
                "deliverable_ids": deliverable_ids,
                "prepared_submission_ids": prepared_sub_ids,
                "workspace_dir": str(workspace_dir),
            }

        except Exception as exc:
            retry_count = int(task.get("retry_count", 0))
            max_retries = int(task.get("max_retries", 3))
            backoff = int(self.config.get("worker.retry_backoff_seconds", 60)) * (2**retry_count)
            if retry_count + 1 < max_retries:
                next_retry = (datetime.now(timezone.utc) + timedelta(seconds=backoff)).isoformat(timespec="seconds")
                self.storage.update_task_checkpoint(
                    task_id,
                    status="queued",
                    last_error=str(exc),
                    increment_retry=True,
                    next_retry_at=next_retry,
                )
            else:
                self.storage.update_task_checkpoint(
                    task_id,
                    status="failed",
                    last_error=str(exc),
                    increment_retry=True,
                )
            self.storage.update_worker_state(clear_current=True, last_error=str(exc))
            self.storage.log_activity(
                "scheduler",
                "task_execution_error",
                {"task_id": task_id, "error": str(exc), "retry_count": retry_count + 1},
                level="ERROR",
            )
            return {"task_id": task_id, "campaign_id": campaign["id"], "status": "error", "error": str(exc)}

    # ------------------------------------------------------------------
    # Autonomous Tick & Resilient Continuous Loop
    # ------------------------------------------------------------------
    def run_cycle(
        self,
        *,
        include_public_cr: bool = True,
        run_discovery: bool = True,
        execute_next: bool = True,
        max_tasks: int | None = None,
    ) -> dict[str, Any]:
        """Run one bounded autonomous iteration: Discover -> Analyze -> Unblock -> Execute -> Monitor."""
        ws = self.storage.get_worker_state()
        if ws["status"] in ("paused", "emergency_stop"):
            return {"skipped": True, "reason": f"Worker is in '{ws['status']}' state."}

        self.storage.update_worker_state(status="running", heartbeat=True)
        cycle_result: dict[str, Any] = {"started_at": utc_now()}

        if run_discovery:
            cycle_result["discovery"] = self.discovery.discover(include_public_cr=include_public_cr)
            ranked = self.analyzer.analyze_all()
            cycle_result["analysis_count"] = len(ranked)
            cycle_result["eligible_count"] = sum(1 for r in ranked if r.get("eligible"))

        # Automatically unblock any paused video tasks whose source files appeared in sources_dir
        unblocked_ids = self.resume_unblocked_source_tasks()
        if unblocked_ids:
            cycle_result["unblocked_task_ids"] = unblocked_ids

        executed_tasks: list[dict[str, Any]] = []
        task_budget = (
            max(0, int(max_tasks))
            if max_tasks is not None
            else max(1, int(self.config.get("worker.max_tasks_per_cycle", 3)))
        )

        if execute_next and task_budget > 0:
            for _ in range(task_budget):
                if self._stop_requested:
                    break
                cur_ws = self.storage.get_worker_state()
                if cur_ws["status"] in ("paused", "stopped", "emergency_stop"):
                    break
                task = self.storage.fetch_next_resumable_task()
                if not task:
                    task = self.enqueue_best_campaign()
                if not task:
                    break
                exec_res = self.execute_task(int(task["id"]))
                executed_tasks.append(exec_res)

        cycle_result["executed_task"] = executed_tasks[0] if executed_tasks else None
        cycle_result["executed_tasks"] = executed_tasks
        cycle_result["monitor"] = self.submissions.monitor_summary()
        cycle_result["finished_at"] = utc_now()
        return cycle_result

    def run_loop(
        self,
        *,
        mode: str = "continuous",
        max_cycles: int | None = None,
        include_public_cr: bool = True,
        with_dashboard: bool = False,
        discover_interval_override: float | None = None,
        execute_interval_override: float | None = None,
        max_tasks_per_cycle: int | None = None,
    ) -> list[dict[str, Any]]:
        """Run resilient continuous or scheduled worker loop with clean signal handling."""
        if mode not in ("continuous", "scheduled", "manual"):
            raise ValueError(f"Unsupported worker mode '{mode}'")

        self._stop_requested = False

        def _handle_signal(signum: int, _frame: Any) -> None:
            logger.info("Received signal %s; stopping cleanly after checkpoint.", signum)
            self._stop_requested = True

        try:
            signal.signal(signal.SIGINT, _handle_signal)
            signal.signal(signal.SIGTERM, _handle_signal)
        except ValueError:
            pass

        pid_path = Path(self.config.get("storage.pid_file"))
        my_pid = os.getpid()
        write_pid = max_cycles is None and mode in ("continuous", "scheduled")
        if write_pid:
            _write_pid_file(pid_path, my_pid)

        dashboard_url: str | None = None
        if with_dashboard:
            _, dashboard_url = _start_dashboard_thread(self.config)

        self.storage.update_worker_state(mode=mode, status="running", heartbeat=True, last_error="")
        discover_interval = float(
            discover_interval_override
            if discover_interval_override is not None
            else self.config.get("worker.discover_interval_seconds", 1800)
        )
        exec_interval = float(
            execute_interval_override
            if execute_interval_override is not None
            else self.config.get("worker.execute_interval_seconds", 60)
        )

        logger.info(
            "Whop Hunter autonomous worker started | mode=%s max_cycles=%s discover_every=%ss cycle_every=%ss%s",
            mode,
            "infinite" if max_cycles is None else max_cycles,
            int(discover_interval),
            int(exec_interval),
            f" dashboard={dashboard_url}" if dashboard_url else "",
        )

        last_disc = 0.0
        cycles_done = 0
        consecutive_errors = 0
        results: list[dict[str, Any]] = []

        try:
            while not self._stop_requested:
                ws = self.storage.get_worker_state()
                if ws["status"] in ("stopped", "emergency_stop"):
                    break
                if ws["status"] == "paused":
                    if max_cycles is not None:
                        break
                    self.storage.update_worker_state(heartbeat=True)
                    time.sleep(min(5.0, max(1.0, exec_interval)))
                    continue

                now_mono = time.monotonic()
                should_discover = (last_disc == 0.0) or ((now_mono - last_disc) >= discover_interval)

                try:
                    res = self.run_cycle(
                        include_public_cr=include_public_cr,
                        run_discovery=should_discover,
                        execute_next=True,
                        max_tasks=max_tasks_per_cycle,
                    )
                    if should_discover:
                        last_disc = now_mono
                    consecutive_errors = 0
                except Exception as exc:
                    consecutive_errors += 1
                    logger.exception("Cycle #%d encountered transient error (continuing loop): %s", cycles_done + 1, exc)
                    self.storage.update_worker_state(last_error=str(exc), heartbeat=True)
                    self.storage.log_activity(
                        "scheduler",
                        "cycle_error_recovered",
                        {"cycle": cycles_done + 1, "consecutive_errors": consecutive_errors, "error": str(exc)},
                        level="ERROR",
                    )
                    res = {"error": str(exc), "cycle": cycles_done + 1, "finished_at": utc_now()}

                results.append(res)
                if max_cycles is None and len(results) > MAX_IN_MEMORY_CYCLE_HISTORY:
                    del results[: len(results) - MAX_IN_MEMORY_CYCLE_HISTORY]
                cycles_done += 1

                disc_info = res.get("discovery") or {}
                exec_list = res.get("executed_tasks") or []
                ready_ct = sum(1 for t in exec_list if t.get("status") == "ready_for_approval")
                paused_ct = sum(1 for t in exec_list if t.get("status") == "paused")
                logger.info(
                    "[Cycle #%d] fetched=%s inserted=%s eligible=%s | executed=%d (ready=%d, awaiting_source=%d)",
                    cycles_done,
                    disc_info.get("fetched", "-"),
                    disc_info.get("inserted", "-"),
                    res.get("eligible_count", "-"),
                    len(exec_list),
                    ready_ct,
                    paused_ct,
                )

                if mode == "manual" or (max_cycles is not None and cycles_done >= max_cycles):
                    break

                base_sleep = discover_interval if mode == "scheduled" else exec_interval
                if consecutive_errors > 0:
                    sleep_sec = min(max(base_sleep, 30.0), 10.0 * (2 ** min(consecutive_errors, 5)))
                else:
                    sleep_sec = base_sleep

                slept = 0.0
                heartbeat_accum = 0.0
                while slept < sleep_sec and not self._stop_requested:
                    if self.storage.get_worker_state()["status"] in ("stopped", "emergency_stop", "paused"):
                        break
                    chunk = min(2.0, sleep_sec - slept)
                    time.sleep(chunk)
                    slept += chunk
                    heartbeat_accum += chunk
                    if heartbeat_accum >= 30.0:
                        self.storage.update_worker_state(heartbeat=True)
                        heartbeat_accum = 0.0
        finally:
            if self.storage.get_worker_state()["status"] == "running":
                self.storage.update_worker_state(status="stopped", clear_current=True)
            if write_pid:
                _remove_pid_file(pid_path, expected_pid=my_pid)

        return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Whop Hunter — Autonomous Worker & Scheduler")
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--mode", choices=["continuous", "scheduled", "manual"], default="continuous")
    parser.add_argument("--max-cycles", type=int, default=0, help="Max iterations (0 = unbounded continuous loop)")
    parser.add_argument("--once", action="store_true", help="Run exactly one cycle and exit")
    parser.add_argument("--no-public", action="store_true", help="Skip live public Discover fetch")
    parser.add_argument("--dashboard", action="store_true", help="Start live local dashboard alongside worker")
    parser.add_argument("--interval", type=float, default=None, help="Override execution cycle sleep seconds")
    parser.add_argument("--discover-interval", type=float, default=None, help="Override discovery sweep seconds")
    parser.add_argument("--action", choices=["run", "status", "pause", "resume", "stop", "emergency-stop"], default="run")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.load(args.config, auto_init=True)
    cfg.ensure_dirs()
    storage = Storage(cfg.get("storage.db_path"))
    worker = AutonomousWorker(cfg, storage)

    if args.action == "status":
        print(json.dumps(worker.status(), indent=2))
    elif args.action == "pause":
        print(json.dumps(worker.pause(), indent=2))
    elif args.action == "resume":
        print(json.dumps(worker.resume(), indent=2))
    elif args.action == "stop":
        print(json.dumps(stop_background_worker(cfg, storage, emergency=False), indent=2))
    elif args.action == "emergency-stop":
        print(json.dumps(stop_background_worker(cfg, storage, emergency=True), indent=2))
    else:
        max_cycles = 1 if args.once else args.max_cycles
        cycles = None if (args.mode in ("continuous", "scheduled") and max_cycles == 0) else max_cycles
        res = worker.run_loop(
            mode=args.mode,
            max_cycles=cycles,
            include_public_cr=not args.no_public,
            with_dashboard=args.dashboard,
            discover_interval_override=args.discover_interval,
            execute_interval_override=args.interval,
        )
        print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
