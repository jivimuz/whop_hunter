#!/usr/bin/env python3
"""Unified CLI entrypoint implementing every `/whop-hunter` slash command.

One-command continuous launch (auto-bootstraps config + DB + loops forever):
  whop-hunter                     -> auto-setup & continuous autonomous loop
  whop-hunter --background        -> start detached background loop (+ live dashboard)
  whop-hunter start               -> alias for default continuous loop
  whop-hunter --once              -> run a single autonomous cycle and exit

Supported subcommands:
  /whop-hunter [start|run]  -> one-command continuous autonomous workflow (default)
  /whop-hunter discover     -> discover
  /whop-hunter analyze      -> analyze
  /whop-hunter execute      -> execute
  /whop-hunter clip         -> clip
  /whop-hunter submit       -> submit
  /whop-hunter monitor      -> monitor
  /whop-hunter earnings     -> earnings
  /whop-hunter status       -> status
  /whop-hunter logs         -> tail background worker logs
  /whop-hunter pause        -> pause
  /whop-hunter resume       -> resume
  /whop-hunter stop         -> stop (halts loop + background daemon)
  /whop-hunter report       -> report
  /whop-hunter approve      -> approve (grant explicit safety approval)
  /whop-hunter setup        -> setup (environment diagnostics)
  /whop-hunter dashboard    -> dashboard (optional local web UI)
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from campaign_analyzer import CampaignAnalyzer
from campaign_discovery import CampaignDiscoveryEngine
from revenue_tracker import RevenueTracker
from scheduler import (
    AutonomousWorker,
    start_background_worker,
    stop_background_worker,
)
from setup import run_diagnostics
from submission_manager import SubmissionManager
from video_clipper import VideoClippingEngine
from whop_hunter.config import Config
from whop_hunter.integrations.chrome_mcp import (
    build_chrome_mcp_plan,
    ingest_chrome_mcp_snapshot,
    load_snapshot_file,
)
from whop_hunter.safety import ApprovalPolicyGuard
from whop_hunter.storage import Storage


def _add_loop_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--mode",
        choices=["continuous", "scheduled", "manual"],
        default=None,
        help="Worker loop mode (default: continuous from config)",
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=0,
        help="Max loop iterations (0 = run continuously forever until stopped)",
    )
    parser.add_argument("--once", action="store_true", help="Run exactly 1 cycle and exit")
    parser.add_argument(
        "-d",
        "--background",
        "--daemon",
        action="store_true",
        dest="background",
        help="Run the continuous loop in the background and return immediately",
    )
    parser.add_argument("--dashboard", action="store_true", default=None, help="Also start the live local web dashboard")
    parser.add_argument("--no-dashboard", action="store_false", dest="dashboard", help="Disable auto-starting the local web dashboard")
    parser.add_argument("--no-public", action="store_true", help="Skip live public Content Rewards Discover fetch")
    parser.add_argument("--interval", type=float, default=None, help="Seconds between execution cycles")
    parser.add_argument("--discover-interval", type=float, default=None, help="Seconds between discovery sweeps")
    parser.add_argument("--max-tasks", type=int, default=None, help="Max tasks executed per cycle")
    parser.add_argument("--source-dir", default=None, help="Watched directory for authorized campaign source videos")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whop-hunter",
        description="Whop Hunter — One-Command Continuous Autonomous Campaign Execution Agent",
    )
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    # Allow one-command shortcuts directly on root: `whop-hunter --background`, `whop-hunter --once`, etc.
    _add_loop_args(parser)

    sub = parser.add_subparsers(dest="command")

    # run / start (default one-command continuous loop)
    p_run = sub.add_parser("run", help="Start one-command continuous autonomous campaign loop")
    _add_loop_args(p_run)
    p_start = sub.add_parser("start", help="Alias for `run` — bootstrap and start continuous loop")
    _add_loop_args(p_start)

    # discover
    p_disc = sub.add_parser("discover", help="Search for new campaigns")
    p_disc.add_argument("--feed", action="append", default=[])
    p_disc.add_argument("--no-public", action="store_true")
    p_disc.add_argument("--enrich", type=int, default=0)
    p_disc.add_argument("--limit", type=int, default=None)

    # analyze
    p_ana = sub.add_parser("analyze", help="Analyze and rank discovered campaigns")
    p_ana.add_argument("--top", type=int, default=15)
    p_ana.add_argument("--all", action="store_true")

    # execute
    p_exe = sub.add_parser("execute", help="Execute a selected campaign or highest-ranked eligible campaign")
    p_exe.add_argument("--campaign-id", type=int, default=None)
    p_exe.add_argument("--task-id", type=int, default=None)
    p_exe.add_argument("--source", default=None, help="Authorized local video or URL for video_clipping campaigns")
    p_exe.add_argument("--transcript", default=None, help="Optional .srt/.vtt/.json transcript")

    # clip
    p_clip = sub.add_parser("clip", help="Run the 4-stage video clipping engine directly")
    p_clip.add_argument("--source", required=True)
    p_clip.add_argument("--out", required=True)
    p_clip.add_argument("--transcript", default=None)
    p_clip.add_argument("--brief", default="")
    p_clip.add_argument("--max-clips", type=int, default=3)

    # submit
    p_sub = sub.add_parser("submit", help="Validate and record a campaign submission")
    p_sub.add_argument("--submission-id", type=int, default=None)
    p_sub.add_argument("--campaign-id", type=int, default=None)
    p_sub.add_argument("--deliverable-id", type=int, default=None)
    p_sub.add_argument("--platform", default="tiktok")
    p_sub.add_argument("--post-url", default=None)
    p_sub.add_argument("--posted-at", default=None)

    # monitor
    p_mon = sub.add_parser("monitor", help="Monitor campaign submissions and status")
    p_mon.add_argument("--submission-id", type=int, default=None)
    p_mon.add_argument("--status", default=None)
    p_mon.add_argument("--views", type=int, default=None)
    p_mon.add_argument("--rejection-reason", default=None)

    # earnings
    p_earn = sub.add_parser("earnings", help="Display earnings and profitability")
    p_earn.add_argument("--period", choices=["daily", "weekly", "monthly", "all"], default="all")
    p_earn.add_argument("--sync-whop", action="store_true")

    # status / logs / pause / resume / stop
    sub.add_parser("status", help="Show current worker and daemon status")
    p_logs = sub.add_parser("logs", help="Show recent lines from the continuous worker log")
    p_logs.add_argument("-n", "--lines", type=int, default=60)
    sub.add_parser("pause", help="Pause autonomous execution")
    sub.add_parser("resume", help="Resume autonomous execution")
    p_stop = sub.add_parser("stop", help="Safely stop all active workers and background daemon")
    p_stop.add_argument("--emergency", action="store_true")

    # report
    p_rep = sub.add_parser("report", help="Generate daily, weekly, or monthly activity & revenue report")
    p_rep.add_argument("--period", choices=["daily", "weekly", "monthly", "all"], default="daily")

    # approve
    p_app = sub.add_parser("approve", help="Record explicit user approval for a gated action")
    p_app.add_argument("--action", required=True, help="e.g. first_public_post, public_post, binding_terms, spend_money")
    p_app.add_argument("--target", required=True, help="Target reference, e.g. submission:1 or campaign:4")
    p_app.add_argument("--scope", choices=["single", "policy"], default="single")

    # chrome-plan & ingest-snapshot (Chrome MCP zero-API-key mode)
    p_cp = sub.add_parser("chrome-plan", help="Emit structured Chrome MCP workflow steps (no API key needed)")
    p_cp.add_argument(
        "action",
        choices=["discover", "inspect_campaign", "join_campaign", "submit_clip", "sync_submissions", "sync_balances"],
    )
    p_cp.add_argument("--campaign-url", default=None)
    p_cp.add_argument("--post-url", default=None)
    p_cp.add_argument("--submission-id", type=int, default=None)

    p_ing = sub.add_parser("ingest-snapshot", help="Ingest JSON snapshot extracted from logged-in Chrome via Chrome MCP")
    p_ing.add_argument("--kind", required=True, choices=["campaigns", "submissions", "balances"])
    p_ing.add_argument("--file", required=True, help="Path to JSON snapshot file")

    # setup
    sub.add_parser("setup", help="Run environment setup diagnostics")

    # dashboard
    p_dash = sub.add_parser("dashboard", help="Launch optional lightweight local web dashboard")
    p_dash.add_argument("--host", default=None)
    p_dash.add_argument("--port", type=int, default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "run"

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Auto-bootstrap user config, runtime directories, and SQLite DB on every command (zero manual setup)
    cfg = Config.load(args.config, auto_init=True)
    if getattr(args, "source_dir", None):
        cfg.raw.setdefault("storage", {})["sources_dir"] = str(Path(args.source_dir).expanduser().resolve())
    cfg.ensure_dirs()
    storage = Storage(cfg.get("storage.db_path"))

    if cmd == "setup":
        res = run_diagnostics(cfg)
        print(json.dumps(res, indent=2))
        return 0 if res["ready"] else 1

    if cmd == "discover":
        engine = CampaignDiscoveryEngine(cfg, storage)
        res = engine.discover(
            include_public_cr=not args.no_public,
            enrich_top_n=args.enrich,
            local_feeds=args.feed,
            limit=args.limit,
        )
        print(json.dumps(res, indent=2))
        return 0

    if cmd == "analyze":
        analyzer = CampaignAnalyzer(cfg, storage)
        ranked = analyzer.analyze_all(status=None if args.all else "active")
        items = ranked if args.all else [r for r in ranked if r["eligible"]]
        print(json.dumps(items[: args.top], indent=2))
        return 0

    if cmd == "execute":
        worker = AutonomousWorker(cfg, storage)
        task_id = args.task_id
        if task_id is None:
            if args.campaign_id is not None:
                camp = storage.get_campaign(args.campaign_id)
                if not camp:
                    raise SystemExit(f"Campaign {args.campaign_id} not found")
                task_id = storage.create_task(
                    campaign_id=args.campaign_id,
                    task_type=camp.get("task_type") or "video_clipping",
                    priority=float(camp.get("score") or 50.0),
                )
            else:
                nxt = storage.fetch_next_resumable_task() or worker.enqueue_best_campaign()
                if not nxt:
                    print(json.dumps({"executed": False, "reason": "No eligible campaigns or queued tasks found."}))
                    return 0
                task_id = int(nxt["id"])
        res = worker.execute_task(task_id, source_video=args.source, transcript_path=args.transcript)
        print(json.dumps(res, indent=2))
        return 0

    if cmd == "clip":
        clipper = VideoClippingEngine(cfg)
        res = clipper.produce_clips(
            args.source,
            args.out,
            transcript_path=args.transcript,
            campaign_brief=args.brief,
            max_clips=args.max_clips,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["passed_count"] > 0 else 1

    if cmd == "submit":
        mgr = SubmissionManager(cfg, storage)
        sub_id = args.submission_id
        if sub_id is None:
            if args.campaign_id is None or args.deliverable_id is None:
                raise SystemExit("Provide either --submission-id or both --campaign-id and --deliverable-id")
            prep = mgr.prepare_submission(
                campaign_id=args.campaign_id,
                deliverable_id=args.deliverable_id,
                platform=args.platform,
            )
            if not prep.get("prepared"):
                print(json.dumps(prep, indent=2))
                return 1
            sub_id = int(prep["submission_id"])
            if not args.post_url:
                print(json.dumps(prep, indent=2))
                return 0
        if not args.post_url:
            raise SystemExit("--post-url is required to record a live submission")
        res = mgr.submit_deliverable(submission_id=sub_id, post_url=args.post_url, posted_at=args.posted_at)
        print(json.dumps(res, indent=2))
        return 0 if res.get("submitted") else 1

    if cmd == "monitor":
        mgr = SubmissionManager(cfg, storage)
        if args.submission_id and args.status:
            res = mgr.update_status(
                submission_id=args.submission_id,
                status=args.status,
                views_count=args.views,
                rejection_reason=args.rejection_reason,
            )
        else:
            res = mgr.monitor_summary()
        print(json.dumps(res, indent=2))
        return 0

    if cmd == "earnings":
        tracker = RevenueTracker(cfg, storage)
        out: dict[str, object] = {}
        if args.sync_whop:
            out["whop_sync"] = tracker.sync_whop_payouts()
        out["summary"] = tracker.summarize(period=args.period)
        print(json.dumps(out, indent=2))
        return 0

    if cmd == "report":
        tracker = RevenueTracker(cfg, storage)
        if args.as_json:
            print(json.dumps(tracker.summarize(period=args.period), indent=2))
        else:
            print(tracker.render_markdown_report(period=args.period))
        return 0

    if cmd == "status":
        worker = AutonomousWorker(cfg, storage)
        print(json.dumps(worker.status(), indent=2))
        return 0

    if cmd == "logs":
        log_path = Path(cfg.get("storage.log_file"))
        if not log_path.exists():
            print(f"No log file yet at {log_path}")
            return 0
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        print("\n".join(lines[-max(1, int(args.lines)) :]))
        return 0

    if cmd == "pause":
        worker = AutonomousWorker(cfg, storage)
        print(json.dumps(worker.pause(), indent=2))
        return 0

    if cmd == "resume":
        worker = AutonomousWorker(cfg, storage)
        print(json.dumps(worker.resume(), indent=2))
        return 0

    if cmd == "stop":
        res = stop_background_worker(cfg, storage, emergency=getattr(args, "emergency", False))
        print(json.dumps(res, indent=2))
        return 0

    if cmd == "approve":
        guard = ApprovalPolicyGuard(cfg, storage)
        aid = guard.grant_approval(args.action, args.target, scope=args.scope)
        print(json.dumps({"approved": True, "approval_id": aid, "action": args.action, "target": args.target, "scope": args.scope}, indent=2))
        return 0

    if cmd == "chrome-plan":
        plan = build_chrome_mcp_plan(
            args.action,
            campaign_url=args.campaign_url,
            post_url=args.post_url,
            submission_id=args.submission_id,
        )
        print(json.dumps(plan, indent=2))
        return 0

    if cmd == "ingest-snapshot":
        payload = load_snapshot_file(args.file)
        res = ingest_chrome_mcp_snapshot(storage, kind=args.kind, payload=payload)
        print(json.dumps(res, indent=2))
        return 0

    if cmd == "dashboard":
        import uvicorn
        from dashboard.app import create_app

        host = args.host or str(cfg.get("dashboard.host", "127.0.0.1"))
        port = int(args.port or cfg.get("dashboard.port", 8787))
        uvicorn.run(create_app(cfg), host=host, port=port, log_level="info")
        return 0

    # default: run / start — One-Command Continuous Autonomous Loop
    mode = getattr(args, "mode", None) or str(cfg.get("worker.mode", "continuous"))
    once = bool(getattr(args, "once", False))
    max_cycles = 1 if once else int(getattr(args, "max_cycles", 0))
    no_public = bool(getattr(args, "no_public", False))
    background = bool(getattr(args, "background", False))
    dash_flag = getattr(args, "dashboard", None)
    with_dashboard = bool(cfg.get("dashboard.auto_start", True)) if dash_flag is None else bool(dash_flag)
    # Do not auto-start dashboard for short bounded `--once` / `--max-cycles N` runs unless explicitly requested
    if dash_flag is None and (once or max_cycles > 0):
        with_dashboard = False

    if background:
        info = start_background_worker(
            cfg,
            cli_script=Path(__file__).resolve(),
            config_path=args.config,
            with_dashboard=with_dashboard,
            no_public=no_public,
            interval=getattr(args, "interval", None),
            discover_interval=getattr(args, "discover_interval", None),
            source_dir=getattr(args, "source_dir", None),
        )
        print(json.dumps(info, indent=2))
        return 0 if (info.get("started") or info.get("already_running")) else 1

    worker = AutonomousWorker(cfg, storage)
    cycles = None if (mode in ("continuous", "scheduled") and max_cycles == 0) else max_cycles
    res = worker.run_loop(
        mode=mode,
        max_cycles=cycles,
        include_public_cr=not no_public,
        with_dashboard=with_dashboard,
        discover_interval_override=getattr(args, "discover_interval", None),
        execute_interval_override=getattr(args, "interval", None),
        max_tasks_per_cycle=getattr(args, "max_tasks", None),
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
