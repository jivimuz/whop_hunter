"""Tests for Whop API v1 integration, Content Rewards discovery, campaign scoring, and task classification."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from campaign_analyzer import CampaignAnalyzer, classify_campaign_task
from campaign_discovery import CampaignDiscoveryEngine, validate_campaign
from whop_hunter.config import Config
from whop_hunter.integrations.content_rewards import parse_discover_html
from whop_hunter.integrations.whop_client import WhopAPIClient, WhopAPIError, verify_whop_webhook
from whop_hunter.storage import Storage


def _make_cfg(tmp_path: Path) -> Config:
    cfg = Config(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "db_path": str(tmp_path / "test.db"),
                "workspace_dir": str(tmp_path / "ws"),
                "log_file": str(tmp_path / "test.log"),
            },
            "whop": {"environment": "sandbox", "api_key_env": "WHOP_API_KEY_TEST_UNSET"},
            "ai": {"default_provider": "heuristic"},
            "scoring": {
                "min_score_threshold": 55.0,
                "min_budget_remaining_usd": 250.0,
                "min_effective_cpm_usd": 0.50,
            },
        }
    )
    cfg.ensure_dirs()
    return cfg


def test_whop_webhook_official_vector_verification() -> None:
    """Verify Standard Webhooks v1 HMAC-SHA256 against the exact official Whop docs test vector."""
    secret = "ws_0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    raw_body = '{"id":"msg_bQPHmO2eBnHYtWWuxAN9K3Xd","type":"payment.succeeded","api_version":"v1"}'
    headers = {
        "webhook-id": "msg_bQPHmO2eBnHYtWWuxAN9K3Xd",
        "webhook-timestamp": "1786381404",
        "webhook-signature": "v1,046B11XXOpx7zrQSTM+XYW8FwYZ+NqHCuvMDAF5Wr/A=",
    }
    parsed = verify_whop_webhook(raw_body, headers, secret, tolerance_seconds=0)
    assert parsed["type"] == "payment.succeeded"
    assert parsed["id"] == "msg_bQPHmO2eBnHYtWWuxAN9K3Xd"

    # Tampered body MUST fail
    with pytest.raises(WhopAPIError, match="Invalid Whop webhook signature"):
        verify_whop_webhook(raw_body.replace("v1", "v2"), headers, secret, tolerance_seconds=0)

    # Stale timestamp outside 5-minute replay window MUST fail
    with pytest.raises(WhopAPIError, match="replay tolerance"):
        verify_whop_webhook(raw_body, headers, secret, tolerance_seconds=300, now_timestamp=1786382000)


def test_whop_client_defaults_to_sandbox_and_reports_unconfigured() -> None:
    client = WhopAPIClient()
    assert client.environment == "sandbox"
    assert client.base_url == "https://sandbox-api.whop.com/api/v1"
    health = client.check_health()
    assert health["connected"] is False
    assert "WHOP_API_KEY" in health["reason"]


def test_parse_discover_html_extracts_rsc_campaign() -> None:
    sample_obj = {
        "id": "1753e992-020d-4224-81ab-503bc5a72516",
        "title": "$$15,000 Gaming Clipping Campaign",
        "brand": "Reach",
        "isVerified": True,
        "category": "Gaming",
        "description": "Clip official streams into 15-55s vertical shorts. Source: https://youtube.com/@example",
        "type": "cpm",
        "payoutSortRaw": 1.75,
        "ratePer1kLabel": "$$1.75",
        "budgetTotalRaw": 15000,
        "budgetSpentRaw": 1500,
        "availableBudgetRaw": 13500,
        "progressPercentage": 10.0,
        "creatorCountRaw": 24,
        "submissionCountRaw": 40,
        "maxPayoutCents": 75000,
        "platforms": ["tiktok", "instagram", "youtube", "x"],
        "requiresApplication": False,
    }
    encoded_chunk = json.dumps(json.dumps(sample_obj))
    html = f'<script>self.__next_f.push([1,{encoded_chunk}])</script>'
    parsed = parse_discover_html(html)
    assert len(parsed) == 1
    c = parsed[0]
    assert c["name"] == "$15,000 Gaming Clipping Campaign"
    assert c["cpm_usd"] == 1.75
    assert c["budget_remaining_usd"] == 13500.0
    assert c["max_payout_usd"] == 750.0
    assert c["competition_indicators"]["participants_count"] == 24
    assert len(c["source_materials"]) == 1
    assert validate_campaign(c) == []


def test_discovery_deduplication_and_analyzer_exclusions(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    storage = Storage(cfg.get("storage.db_path"))

    feed_file = tmp_path / "feed.json"
    feed_file.write_text(
        json.dumps(
            {
                "campaigns": [
                    {
                        "external_id": "camp-high-value",
                        "source": "local_feed",
                        "name": "Podcast Clipping Bounty",
                        "url": "https://contentrewards.com/c/campaigns/camp-high-value",
                        "creator": "Verified Brand",
                        "creator_verified": True,
                        "description": "Clip high-retention moments from our weekly business podcast into 15-50s vertical shorts for TikTok, Reels, and Shorts.",
                        "payment_model": "cpm",
                        "cpm_usd": 2.00,
                        "budget_total_usd": 10000,
                        "budget_spent_usd": 1000,
                        "budget_remaining_usd": 9000,
                        "min_payout_usd": 5.0,
                        "max_payout_usd": 1000.0,
                        "required_platforms": ["tiktok", "instagram", "youtube"],
                        "source_materials": [{"title": "Podcast Pack", "url": "https://example.com/pod", "authorized": True}],
                        "competition_indicators": {"participants_count": 12, "budget_utilization_pct": 10.0},
                        "status": "active",
                    },
                    {
                        "external_id": "camp-depleted",
                        "source": "local_feed",
                        "name": "Depleted Clipping Campaign",
                        "url": "https://contentrewards.com/c/campaigns/camp-depleted",
                        "creator": "Old Brand",
                        "payment_model": "cpm",
                        "cpm_usd": 2.00,
                        "budget_total_usd": 5000,
                        "budget_spent_usd": 5000,
                        "budget_remaining_usd": 0,
                        "status": "budget_depleted",
                    },
                    {
                        "external_id": "camp-unclear-pay",
                        "source": "local_feed",
                        "name": "Unclear Payment Campaign",
                        "url": "https://contentrewards.com/c/campaigns/camp-unclear-pay",
                        "creator": "Mystery Brand",
                        "payment_model": "unknown",
                        "status": "active",
                    },
                    {
                        "external_id": "camp-prohibited",
                        "source": "local_feed",
                        "name": "Buy Views Spam Campaign",
                        "url": "https://contentrewards.com/c/campaigns/camp-prohibited",
                        "creator": "Shady",
                        "description": "Buy views and spam comments to hit 100k.",
                        "payment_model": "cpm",
                        "cpm_usd": 3.00,
                        "budget_remaining_usd": 5000,
                        "status": "active",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    disc = CampaignDiscoveryEngine(cfg, storage)
    res1 = disc.discover(include_public_cr=False, local_feeds=[str(feed_file)])
    assert res1["inserted"] == 4
    assert res1["invalid"] == 0

    # Re-running discovery must deduplicate (0 newly inserted, 4 updated)
    res2 = disc.discover(include_public_cr=False, local_feeds=[str(feed_file)])
    assert res2["inserted"] == 0
    assert res2["updated"] == 4

    analyzer = CampaignAnalyzer(cfg, storage)
    ranked = analyzer.analyze_all(status=None)
    by_ext = {r["external_id"]: r for r in ranked}

    assert by_ext["camp-high-value"]["eligible"] is True
    assert by_ext["camp-high-value"]["score"] >= 75.0
    assert by_ext["camp-high-value"]["task_type"] == "video_clipping"
    assert by_ext["camp-high-value"]["score_breakdown"]["factors"]["acceptance_probability"]["label"] == "estimate_from_observed_signals"

    assert by_ext["camp-depleted"]["eligible"] is False
    assert by_ext["camp-unclear-pay"]["eligible"] is False
    assert by_ext["camp-prohibited"]["eligible"] is False
    assert by_ext["camp-prohibited"]["task_type"] == "unsupported"


def test_task_classifier_routes_non_video_and_honest_unsupported() -> None:
    assert classify_campaign_task({"name": "YouTube Thumbnail Contest", "description": "Design 3 thumbnails"})[0] == "graphic_design"
    assert classify_campaign_task({"name": "SaaS Product Description Copywriting", "description": "Write landing copy"})[0] == "copywriting"
    assert classify_campaign_task({"name": "Competitor Research Sprint", "description": "Deliver market research brief"})[0] == "research"
    assert classify_campaign_task({"name": "X Post Promo", "description": "Write a LinkedIn post and X post thread"})[0] == "social_media_post"
    assert classify_campaign_task({"name": "Unbox Physical Gadget", "description": "Must own physical product and film yourself"})[0] == "unsupported"


def test_chrome_mcp_zero_api_key_plans_and_snapshot_ingestion(tmp_path: Path) -> None:
    from whop_hunter.integrations.chrome_mcp import build_chrome_mcp_plan, ingest_chrome_mcp_snapshot

    cfg = _make_cfg(tmp_path)
    storage = Storage(cfg.get("storage.db_path"))

    plan_disc = build_chrome_mcp_plan("discover")
    assert plan_disc["mode"] == "chrome_mcp"
    assert plan_disc["requires_user_approval"] is False
    assert "contentrewards.com/c/discover" in plan_disc["target_url"]

    plan_submit = build_chrome_mcp_plan("submit_clip", campaign_url="https://contentrewards.com/c/campaigns/abc", submission_id=1)
    assert plan_submit["requires_user_approval"] is True
    assert plan_submit["approval_action_type"] == "first_public_post"

    # Ingest campaigns snapshot from logged-in Chrome (no API key)
    c_res = ingest_chrome_mcp_snapshot(
        storage,
        kind="campaigns",
        payload={
            "campaigns": [
                {
                    "name": "Chrome Discovered Clipping Campaign",
                    "url": "https://contentrewards.com/c/campaigns/chrome-camp-1",
                    "creator": "Creator Studio",
                    "cpm_usd": 2.0,
                    "budget_total_usd": 8000,
                    "budget_remaining_usd": 7500,
                    "required_platforms": ["tiktok", "youtube"],
                }
            ]
        },
    )
    assert c_res["inserted"] == 1
    camp = storage.get_campaign_by_external_id("chrome-camp-1")
    assert camp is not None

    # Ingest balances snapshot with idempotent duplicate external_ref protection
    bal_payload = {
        "entries": [
            {"stage": "cleared_cr", "amount_usd": 35.0, "external_ref": "cr_snap_1"},
            {"stage": "paid_out", "amount_usd": 110.0, "external_ref": "whop_wd_1"},
        ]
    }
    b_res1 = ingest_chrome_mcp_snapshot(storage, kind="balances", payload=bal_payload)
    assert b_res1["recorded"] == 2
    b_res2 = ingest_chrome_mcp_snapshot(storage, kind="balances", payload=bal_payload)
    assert b_res2["recorded"] == 0
    assert b_res2["skipped_duplicates"] == 2

