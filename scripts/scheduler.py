#!/usr/bin/env python3
"""Continuous Autonomous Worker Loop, Persistent Task Queue Scheduler, and Recovery Engine.

Execution cycle:
  DISCOVER -> FILTER & ANALYZE -> SELECT BEST CAMPAIGN -> READ REQUIREMENTS ->
  EXECUTE TASK (Video Clipping or Modular Executor) -> QUALITY CONTROL ->
  PREPARE SUBMISSION / CHECK APPROVAL POLICY -> MONITOR STATUS -> TRACK REVENUE -> REPEAT

Features:
- Modes: continuous, scheduled, manual
- Persistent checkpoint/recovery across process restarts
- Bounded intervals, max concurrent jobs, exponential retry backoff
- Pause, resume, graceful stop, and emergency stop via persistent worker_state
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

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
        waiting_approval = len(self.storage.list_tasks(status="ready_for_approval"))
        completed = len(self.storage.list_tasks(status="completed"))
        failed = len(self.storage.list_tasks(status="failed"))
        return {
            "worker_state": ws,
            "queue_counts": {
                "queued": queued,
                "active": active,
                "ready_for_approval": waiting_approval,
                "completed": completed,
                "failed": failed,
            },
            "campaigns_total": len(self.storage.list_campaigns(limit=500)),
            "campaigns_eligible": len(self.storage.list_campaigns(eligible_only=True, limit=500)),
            "submissions_summary": self.submissions.monitor_summary(),
        }

    # ------------------------------------------------------------------
    # Campaign Selection & Task Enqueuing
    # ------------------------------------------------------------------
    def enqueue_best_campaign(self) -> dict[str, Any] | None:
        """Select the highest-scoring eligible campaign not currently queued/completed."""
        eligible = self.storage.list_campaigns(status="active", eligible_only=True, limit=50)
        if not eligible:
            return None

        existing_tasks = self.storage.list_tasks(limit=500)
        busy_or_done = {
            t["campaign_id"]
            for t in existing_tasks
            if t["status"] in ("queued", "analyzing", "producing", "qc_pending", "ready_for_approval", "submitting", "completed")
        }

        for camp in eligible:
            if camp["id"] in busy_or_done:
                continue
            task_type = camp.get("task_type") or "unclassified"
            if task_type in ("unclassified", "unsupported"):
                continue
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
        return None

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

            # Reload task after checkpoint advance
            task = self.storage.get_task(task_id) or task
            cp = dict(task.get("checkpoint") or {})

            # Checkpoint 2: Production & QC
            deliverable_ids: list[int] = list(cp.get("deliverable_ids") or [])
            if task["checkpoint_step"] in ("producing", "qc_pending") and not deliverable_ids:
                if task["task_type"] == "video_clipping":
                    resolved_source = cp.get("source_video") or self._find_local_source(campaign)
                    if not resolved_source:
                        # Honest pause: campaign requires user to join & download locked footage pack
                        note = (
                            "Campaign requires authorized source video (join campaign on Content Rewards "
                            "and supply `--source <video_path>` to resume this task)."
                        )
                        self.storage.update_task_checkpoint(
                            task_id,
                            status="paused",
                            checkpoint_step="awaiting_source_material",
                            checkpoint={"needs_source_material": True, "campaign_url": campaign["url"]},
                            last_error=note,
                        )
                        self.storage.update_worker_state(clear_current=True)
                        return {"task_id": task_id, "status": "paused", "reason": note}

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
                        return {"task_id": task_id, "status": "failed", "reason": exec_res["reason"]}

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
            return {"task_id": task_id, "status": "error", "error": str(exc)}

    @staticmethod
    def _find_local_source(campaign: dict[str, Any]) -> str | None:
        for mat in campaign.get("source_materials") or []:
            lp = mat.get("local_path")
            if lp and Path(lp).exists():
                return str(Path(lp).resolve())
        return None

    # ------------------------------------------------------------------
    # Autonomous Tick & Loop
    # ------------------------------------------------------------------
    def run_cycle(
        self,
        *,
        include_public_cr: bool = True,
        run_discovery: bool = True,
        execute_next: bool = True,
    ) -> dict[str, Any]:
        """Run one bounded autonomous iteration: Discover -> Analyze -> Enqueue -> Execute -> Monitor."""
        ws = self.storage.get_worker_state()
        if ws["status"] in ("paused", "emergency_stop"):
            return {"skipped": True, "reason": f"Worker is in '{ws['status']}' state."}

        self.storage.update_worker_state(status="running", heartbeat=True)
        cycle_result: dict[str, Any] = {"started_at": utc_now()}

        if run_discovery:
            cycle_result["discovery"] = self.discovery.discover(include_public_cr=include_public_cr)
            cycle_result["analysis_count"] = len(self.analyzer.analyze_all())

        # Resume any unfinished task first, else pick best new campaign
        task = self.storage.fetch_next_resumable_task()
        if not task:
            task = self.enqueue_best_campaign()

        if execute_next and task:
            cycle_result["executed_task"] = self.execute_task(int(task["id"]))
        else:
            cycle_result["executed_task"] = None

        cycle_result["monitor"] = self.submissions.monitor_summary()
        cycle_result["finished_at"] = utc_now()
        return cycle_result

    def run_loop(
        self,
        *,
        mode: str = "continuous",
        max_cycles: int | None = None,
        include_public_cr: bool = True,
    ) -> list[dict[str, Any]]:
        """Run controlled continuous or scheduled worker loop with clean signal handling."""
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
            # Signal registration only works in main thread
            pass

        self.storage.update_worker_state(mode=mode, status="running", heartbeat=True)
        discover_interval = float(self.config.get("worker.discover_interval_seconds", 1800))
        exec_interval = float(self.config.get("worker.execute_interval_seconds", 60))

        last_disc = 0.0
        cycles_done = 0
        results: list[dict[str, Any]] = []

        while not self._stop_requested:
            ws = self.storage.get_worker_state()
            if ws["status"] in ("stopped", "emergency_stop"):
                break
            if ws["status"] == "paused":
                if max_cycles is not None:
                    break
                time.sleep(min(5.0, exec_interval))
                continue

            now_mono = time.monotonic()
            should_discover = (last_disc == 0.0) or ((now_mono - last_disc) >= discover_interval)
            res = self.run_cycle(include_public_cr=include_public_cr, run_discovery=should_discover, execute_next=True)
            if should_discover:
                last_disc = now_mono
            results.append(res)
            cycles_done += 1

            if mode == "manual" or (max_cycles is not None and cycles_done >= max_cycles):
                break

            sleep_sec = discover_interval if mode == "scheduled" else exec_interval
            # Sleep in short slices so pause/stop responds promptly
            slept = 0.0
            while slept < sleep_sec and not self._stop_requested:
                if self.storage.get_worker_state()["status"] in ("stopped", "emergency_stop", "paused"):
                    break
                chunk = min(2.0, sleep_sec - slept)
                time.sleep(chunk)
                slept += chunk

        if self.storage.get_worker_state()["status"] == "running":
            self.storage.update_worker_state(status="stopped", clear_current=True)
        return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Whop Hunter — Autonomous Worker & Scheduler")
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--mode", choices=["continuous", "scheduled", "manual"], default="manual")
    parser.add_argument("--max-cycles", type=int, default=1, help="Max iterations (omit or 0 for unbounded continuous mode)")
    parser.add_argument("--no-public", action="store_true", help="Skip live public Discover fetch")
    parser.add_argument("--action", choices=["run", "status", "pause", "resume", "stop", "emergency-stop"], default="run")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.load(args.config)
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
        print(json.dumps(worker.stop(emergency=False), indent=2))
    elif args.action == "emergency-stop":
        print(json.dumps(worker.stop(emergency=True), indent=2))
    else:
        cycles = None if (args.mode in ("continuous", "scheduled") and args.max_cycles == 0) else args.max_cycles
        res = worker.run_loop(mode=args.mode, max_cycles=cycles, include_public_cr=not args.no_public)
        print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
