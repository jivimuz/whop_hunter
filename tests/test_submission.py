"""Tests for Safety Approval Policy, Submission Manager, Revenue Accounting, Crash-Resumable Worker, Dashboard, and Skill Validation."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.app import create_app
from revenue_tracker import RevenueTracker
from scheduler import AutonomousWorker
from submission_manager import SubmissionManager
from whop_hunter.config import Config
from whop_hunter.safety import ApprovalPolicyGuard
from whop_hunter.storage import Storage


def _setup_env(tmp_path: Path, *, auto_publish: bool = False) -> tuple[Config, Storage]:
    cfg = Config(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "db_path": str(tmp_path / "test.db"),
                "workspace_dir": str(tmp_path / "ws"),
                "log_file": str(tmp_path / "test.log"),
            },
            "whop": {"environment": "sandbox"},
            "ai": {"default_provider": "heuristic"},
            "safety": {
                "require_approval_first_public_post": True,
                "require_approval_binding_terms": True,
                "require_approval_spending": True,
                "require_approval_security_changes": True,
                "require_approval_irreversible_actions": True,
                "autonomous_publishing": {
                    "enabled": auto_publish,
                    "allowed_platforms": ["tiktok"] if auto_publish else [],
                    "max_posts_per_day_per_platform": 2,
                    "require_qc_pass": True,
                },
            },
        }
    )
    cfg.ensure_dirs()
    return cfg, Storage(cfg.get("storage.db_path"))


def _seed_campaign_and_deliverable(storage: Storage, tmp_path: Path) -> tuple[int, int]:
    cid, _ = storage.upsert_campaign(
        {
            "external_id": "sub-test-camp-1",
            "source": "local_feed",
            "name": "Creator Clipping Test Campaign",
            "url": "https://contentrewards.com/c/campaigns/sub-test-camp-1",
            "creator": "Test Creator",
            "creator_verified": True,
            "description": "Clip highlights and post to TikTok or Instagram Reels.",
            "payment_model": "cpm",
            "cpm_usd": 2.00,
            "creator_fee_pct": 10.0,
            "budget_total_usd": 5000.0,
            "budget_spent_usd": 500.0,
            "budget_remaining_usd": 4500.0,
            "max_payout_usd": 500.0,
            "required_platforms": ["tiktok", "instagram"],
            "status": "active",
        }
    )
    storage.update_campaign_analysis(
        cid,
        task_type="copywriting",
        eligible=True,
        exclusion_reasons=[],
        score=82.0,
        score_breakdown={},
    )
    artifact = tmp_path / "clip_01.mp4"
    artifact.write_bytes(b"real-deliverable-payload-bytes" * 100)
    did = storage.record_deliverable(
        campaign_id=cid,
        task_id=None,
        deliverable_type="video_clip_9_16",
        file_path=str(artifact),
        content_hash="a" * 64,
        qc_passed=True,
        qc_report={"passed": True},
        production_seconds=1800.0,  # 0.5 hr
    )
    return cid, did


def test_safety_policy_blocks_sensitive_actions_until_approved(tmp_path: Path) -> None:
    cfg, storage = _setup_env(tmp_path)
    guard = ApprovalPolicyGuard(cfg, storage)

    for action in ("binding_terms", "spend_money", "security_change", "irreversible_action", "first_public_post"):
        dec = guard.check_action(action, "target:1", platform="tiktok", qc_passed=True)
        assert dec.allowed is False
        assert dec.requires_user_approval is True

    # Grant explicit approval for binding_terms
    guard.grant_approval("binding_terms", "target:1")
    dec_after = guard.check_action("binding_terms", "target:1")
    assert dec_after.allowed is True


def test_submission_approval_sla_duplicate_and_rejection_learning(tmp_path: Path) -> None:
    cfg, storage = _setup_env(tmp_path)
    cid, did = _seed_campaign_and_deliverable(storage, tmp_path)
    mgr = SubmissionManager(cfg, storage)

    # 1. Prepare submission
    prep = mgr.prepare_submission(campaign_id=cid, deliverable_id=did, platform="tiktok")
    assert prep["prepared"] is True
    sub_id = prep["submission_id"]

    # 2. Submitting without first-time approval MUST be blocked
    blocked = mgr.submit_deliverable(submission_id=sub_id, post_url="https://www.tiktok.com/@creator/video/111")
    assert blocked["submitted"] is False
    assert blocked["requires_user_approval"] is True

    # 3. Grant explicit first-time public post approval and submit within 30-min SLA
    mgr.guard.grant_approval("first_public_post", f"submission:{sub_id}")
    posted_10_min_ago = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
    ok = mgr.submit_deliverable(
        submission_id=sub_id,
        post_url="https://www.tiktok.com/@creator/video/111",
        posted_at=posted_10_min_ago,
    )
    assert ok["submitted"] is True
    assert ok["sla_within_30_min"] is True
    assert ok["warnings"] == []

    # 4. Duplicate deliverable hash MUST be rejected for the same campaign
    dup_prep = mgr.prepare_submission(campaign_id=cid, deliverable_id=did, platform="tiktok")
    assert dup_prep["prepared"] is False
    assert any("Duplicate content hash" in e for e in dup_prep["errors"])

    # 5. Rejection triggers automated root-cause lesson persistence
    upd = mgr.update_status(
        submission_id=sub_id,
        status="rejected",
        views_count=3200,
        rejection_reason="Rejected because of TikTok watermark from another editor",
    )
    assert upd["lesson_recorded"] is not None
    assert upd["lesson_recorded"]["category"] == "watermark_violation"
    assert len(storage.list_lessons()) == 1


def test_revenue_tracker_strict_stage_accounting(tmp_path: Path) -> None:
    cfg, storage = _setup_env(tmp_path)
    cid, did = _seed_campaign_and_deliverable(storage, tmp_path)
    sub_id = storage.create_submission(campaign_id=cid, deliverable_id=did, platform="tiktok", status="approved")
    tracker = RevenueTracker(cfg, storage)

    # Record 50,000 views projection -> $100 gross - 10% fee = $90 estimated (NOT actual payout!)
    est = tracker.record_estimated_from_views(campaign_id=cid, submission_id=sub_id, views=50000)
    assert est["stage"] == "estimated"
    assert est["net_estimated_usd"] == 90.0

    # Record $40 approved reward (still not paid out)
    tracker.record_approved_reward(amount_usd=40.0, fee_pct=10.0, campaign_id=cid, submission_id=sub_id)

    # Record $25 actual completed payout via Whop and $5 actual operating cost
    tracker.record_completed_payout(amount_usd=25.0, fee_usd=0.0, external_ref="wdrl_test_001")
    storage.record_operating_cost(category="ai_api", amount_usd=5.0, campaign_id=cid)

    summary = tracker.summarize(period="all")
    assert summary["earnings_usd"]["estimated_unapproved"] == 90.0
    assert summary["earnings_usd"]["approved_rewards"] == 36.0
    assert summary["earnings_usd"]["actual_completed_payouts"] == 25.0
    # Strict Net Profit = $25 actual payout - $5 operating cost = $20 (NEVER includes estimated/approved!)
    assert summary["profitability"]["net_profit_actual_usd"] == 20.0
    # Production time = 0.5 hr -> $40/hr actual effective hourly rate
    assert summary["profitability"]["effective_hourly_actual_usd"] == 40.0

    md = tracker.render_markdown_report(period="daily")
    assert "Actual Completed Payouts" in md
    assert "$25.00" in md


def test_autonomous_worker_checkpoint_resume_pause_and_dashboard(tmp_path: Path) -> None:
    cfg, storage = _setup_env(tmp_path)
    cid, _ = _seed_campaign_and_deliverable(storage, tmp_path)

    # Simulate an interrupted task stuck at 'producing' checkpoint before restart
    tid = storage.create_task(campaign_id=cid, task_type="copywriting", priority=90.0)
    storage.update_task_checkpoint(tid, status="producing", checkpoint_step="producing", checkpoint={"resumed_flag": True})

    # Instantiate fresh worker (simulating process restart)
    worker = AutonomousWorker(cfg, storage)

    # Pause blocks execution cycle
    worker.pause()
    skipped = worker.run_cycle(include_public_cr=False, run_discovery=False)
    assert skipped.get("skipped") is True

    # Resume and execute bounded continuous mode (1 cycle) -> resumes interrupted task to ready_for_approval
    worker.resume()
    results = worker.run_loop(mode="continuous", max_cycles=1, include_public_cr=False)
    assert len(results) == 1
    exec_res = results[0]["executed_task"]
    assert exec_res["task_id"] == tid
    assert exec_res["status"] == "ready_for_approval"
    assert len(exec_res["deliverable_ids"]) == 1
    assert len(exec_res["prepared_submission_ids"]) == 1

    # Emergency stop updates persistent state
    stopped = worker.stop(emergency=True)
    assert stopped["status"] == "emergency_stop"

    # Verify optional FastAPI dashboard endpoints
    app = create_app(cfg)
    client = TestClient(app)
    resp = client.get("/api/overview")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"]["worker_state"]["status"] == "emergency_stop"
    assert client.get("/").status_code == 200
    assert client.post("/api/worker/resume").json()["status"] == "running"


def test_agent_skills_and_claude_plugin_manifests_valid() -> None:
    """Validate SKILL.md YAML frontmatter and Claude Code plugin/marketplace manifests."""
    skill_md = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\n")
    parts = skill_md.split("---", 2)
    fm = yaml.safe_load(parts[1])
    assert fm["name"] == "whop-hunter"
    assert "whop" in fm["description"].lower()
    assert "/whop-hunter" in fm["description"]

    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "whop-hunter"
    assert market["plugins"][0]["name"] == plugin["name"]

    for ref_file in (
        "references/whop-api.md",
        "references/campaign-analysis.md",
        "references/clipping-workflow.md",
        "references/submission-workflow.md",
        "references/quality-control.md",
        "references/safety-policy.md",
    ):
        assert (ROOT / ref_file).exists(), f"Missing reference file: {ref_file}"
