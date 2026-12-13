"""Chrome MCP Browser-Session Integration Adapter (Zero-API-Key Mode).

Enables AI hosts (Claude Code, Google Antigravity, etc.) that have a local Chrome MCP
server attached to the user's already logged-in Chrome browser to operate Whop and
Content Rewards directly without requiring a WHOP_API_KEY.

This module provides:
1. Structured Chrome MCP workflow plans (URLs, read-only extraction targets, and
   approval-gated action checkpoints) for `contentrewards.com` and `whop.com`.
2. Strict DOM/JSON snapshot ingestion helpers that validate data extracted via
   Chrome MCP and persist campaigns, submission statuses, and balances into SQLite.

Safety invariants:
- Never requests or stores raw passwords, cookies, or session tokens.
- Never bypasses login walls, 2FA, CAPTCHAs, or anti-bot checks.
- Always preserves ApprovalPolicyGuard gates before first-time public posting,
  binding terms, spending money, security changes, or irreversible actions.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..storage import Storage, utc_now

ALLOWED_CHROME_MCP_ORIGINS = (
    "https://contentrewards.com",
    "https://whop.com",
)


def build_chrome_mcp_plan(action: str, **kwargs: Any) -> dict[str, Any]:
    """Return a structured, host-agnostic Chrome MCP execution plan for the AI agent."""
    action = action.strip().lower()

    if action == "discover":
        return {
            "action": "discover",
            "mode": "chrome_mcp",
            "requires_user_approval": False,
            "target_url": "https://contentrewards.com/c/discover",
            "steps": [
                "Use Chrome MCP to open or focus https://contentrewards.com/c/discover in the user's logged-in Chrome.",
                "If redirected to login or a CAPTCHA/bot check, STOP and ask the user to sign in manually in Chrome.",
                "Scroll/load active campaigns and extract for each card: id/url, title, brand, verified, payment_model, cpm_usd, budget_total_usd, budget_remaining_usd, participants_count, platforms, description.",
                "Save extracted JSON to a file and run: `whop-hunter ingest-snapshot --kind campaigns --file <path.json>`.",
            ],
            "expected_snapshot_schema": {
                "campaigns": [
                    {
                        "external_id": "uuid-or-slug",
                        "name": "Campaign Title",
                        "url": "https://contentrewards.com/c/campaigns/<uuid>",
                        "creator": "Brand Name",
                        "payment_model": "cpm",
                        "cpm_usd": 1.75,
                        "budget_total_usd": 6000,
                        "budget_remaining_usd": 5200,
                        "required_platforms": ["tiktok", "instagram", "youtube"],
                        "status": "active",
                    }
                ]
            },
        }

    if action == "inspect_campaign":
        url = str(kwargs.get("campaign_url") or "")
        return {
            "action": "inspect_campaign",
            "mode": "chrome_mcp",
            "requires_user_approval": False,
            "target_url": url or "https://contentrewards.com/c/campaigns/<uuid>",
            "steps": [
                f"Navigate via Chrome MCP to {url or 'the campaign URL'} using the logged-in Chrome session.",
                "Read full brief, content restrictions, min/max payout, required platforms, hashtags/@mentions, and whether reference materials require joining.",
                "Save extracted details JSON and ingest via `whop-hunter ingest-snapshot --kind campaigns --file <path.json>`.",
            ],
        }

    if action == "join_campaign":
        url = str(kwargs.get("campaign_url") or "")
        return {
            "action": "join_campaign",
            "mode": "chrome_mcp",
            "requires_user_approval": True,
            "approval_action_type": "binding_terms",
            "target_url": url or "https://contentrewards.com/c/campaigns/<uuid>",
            "steps": [
                "Verify explicit user approval for joining if campaign includes binding creator terms or application requirements.",
                f"Open {url or 'the campaign URL'} in logged-in Chrome via Chrome MCP and click 'Join Campaign'.",
                "Once joined, list unlocked reference materials / authorized footage links (Google Drive, Dropbox, YouTube channels) and download authorized source videos.",
                "Record joined status in SQLite.",
            ],
        }

    if action == "submit_clip":
        url = str(kwargs.get("campaign_url") or "")
        post_url = str(kwargs.get("post_url") or "")
        sub_id = kwargs.get("submission_id")
        return {
            "action": "submit_clip",
            "mode": "chrome_mcp",
            "requires_user_approval": True,
            "approval_action_type": "first_public_post",
            "target_url": url or "https://contentrewards.com/c/campaigns/<uuid>",
            "steps": [
                "Confirm deliverable passed automated QC (`qc_passed == True`) and user approved public submission (`whop-hunter approve`).",
                "Verify the social account (TikTok/Instagram/YouTube/X) is linked in Content Rewards.",
                f"Within 30 minutes of publishing {post_url or '<live_post_url>'}, open {url or 'the campaign submission tab'} in logged-in Chrome via Chrome MCP.",
                "Paste the live post URL into the campaign's Submit Clip form and submit.",
                f"Record the submission in Whop Hunter: `whop-hunter submit --submission-id {sub_id or '<id>'} --post-url <live_post_url>`.",
            ],
        }

    if action == "sync_submissions":
        return {
            "action": "sync_submissions",
            "mode": "chrome_mcp",
            "requires_user_approval": False,
            "target_url": "https://contentrewards.com/c/submissions",
            "steps": [
                "Open the user's submissions/clips tab in logged-in Chrome via Chrome MCP.",
                "Extract each submission's post_url or submission_id, status (pending_review/approved/rejected/flagged/overdue), views_count, and any written rejection_reason.",
                "Ingest via `whop-hunter ingest-snapshot --kind submissions --file <path.json>`.",
            ],
            "expected_snapshot_schema": {
                "submissions": [
                    {
                        "submission_id": 1,
                        "post_url": "https://www.tiktok.com/@you/video/123",
                        "status": "approved",
                        "views_count": 12500,
                        "rejection_reason": None,
                    }
                ]
            },
        }

    if action == "sync_balances":
        return {
            "action": "sync_balances",
            "mode": "chrome_mcp",
            "requires_user_approval": False,
            "target_urls": [
                "https://contentrewards.com/c/earnings",
                "https://whop.com/balances",
            ],
            "steps": [
                "Open Content Rewards Earnings page in logged-in Chrome via Chrome MCP (NO WHOP_API_KEY needed).",
                "Read queued/arriving rewards (`pending_review`), approved rewards (`approved`), and available Content Rewards Balance (`cleared_cr`).",
                "Open https://whop.com/balances in logged-in Chrome via Chrome MCP and read completed bank/PayPal/wallet withdrawals (`paid_out`).",
                "Ingest via `whop-hunter ingest-snapshot --kind balances --file <path.json>`.",
                "NEVER trigger a withdrawal or modify payout methods without explicit user approval (`irreversible_action`).",
            ],
            "expected_snapshot_schema": {
                "entries": [
                    {
                        "stage": "cleared_cr",
                        "amount_usd": 45.0,
                        "external_ref": "cr_bal_2026_12_13",
                        "note": "Observed from Content Rewards Earnings page via Chrome MCP",
                    },
                    {
                        "stage": "paid_out",
                        "amount_usd": 120.0,
                        "fee_usd": 0.0,
                        "external_ref": "whop_wd_2026_12_13",
                        "note": "Observed completed withdrawal on whop.com/balances via Chrome MCP",
                    },
                ]
            },
        }

    raise ValueError(
        f"Unknown Chrome MCP action '{action}'. "
        "Supported actions: discover, inspect_campaign, join_campaign, submit_clip, sync_submissions, sync_balances"
    )


def _slug_from_url(url: str, fallback: str) -> str:
    m = re.search(r"/campaigns/([A-Za-z0-9_-]+)", url or "")
    if m:
        return m.group(1)
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", fallback).strip("-").lower()
    return cleaned[:48] or f"cr-{int(len(url or '') + 1)}"


def ingest_chrome_mcp_snapshot(
    storage: Storage,
    *,
    kind: str,
    payload: dict[str, Any] | list[Any],
) -> dict[str, Any]:
    """Validate and persist a JSON snapshot extracted from logged-in Chrome via Chrome MCP."""
    kind = kind.strip().lower()
    now = utc_now()

    if kind == "campaigns":
        items = payload.get("campaigns", []) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise ValueError("Campaigns snapshot must be a list or {'campaigns': [...]}")
        inserted = 0
        updated = 0
        for item in items:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            url = str(item.get("url") or "")
            ext_id = str(item.get("external_id") or _slug_from_url(url, str(item["name"])))
            normalized = dict(item)
            normalized["external_id"] = ext_id
            normalized.setdefault("source", "content_rewards")
            normalized.setdefault("url", url or f"https://contentrewards.com/c/campaigns/{ext_id}")
            normalized.setdefault("creator", "Unknown")
            normalized.setdefault("payment_model", "cpm" if item.get("cpm_usd") else "unknown")
            normalized.setdefault("status", "active")
            normalized.setdefault("discovered_at", now)
            _, created = storage.upsert_campaign(normalized)
            if created:
                inserted += 1
            else:
                updated += 1
        storage.update_worker_state(last_discover_at=now)
        res = {"kind": "campaigns", "via": "chrome_mcp", "inserted": inserted, "updated": updated}
        storage.log_activity("chrome_mcp", "campaigns_snapshot_ingested", res)
        return res

    if kind == "submissions":
        items = payload.get("submissions", []) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise ValueError("Submissions snapshot must be a list or {'submissions': [...]}")
        updated = 0
        lessons_added = 0
        existing_subs = storage.list_submissions(limit=500)
        by_url = {s["post_url"]: s for s in existing_subs if s.get("post_url")}
        for item in items:
            if not isinstance(item, dict):
                continue
            sub_id = item.get("submission_id")
            if sub_id is None and item.get("post_url") in by_url:
                sub_id = by_url[item["post_url"]]["id"]
            if sub_id is None:
                continue
            status = item.get("status")
            views = item.get("views_count")
            rej = item.get("rejection_reason")
            storage.update_submission(
                int(sub_id),
                status=str(status) if status else None,
                views_count=int(views) if views is not None else None,
                rejection_reason=str(rej) if rej else None,
            )
            updated += 1
            if str(status).lower() == "rejected" and rej:
                sub_row = storage.get_submission(int(sub_id))
                storage.record_lesson(
                    campaign_id=sub_row["campaign_id"] if sub_row else None,
                    submission_id=int(sub_id),
                    category="chrome_mcp_rejection",
                    rejection_reason=str(rej),
                    remediation=f"Address rejection reason observed in Content Rewards: {str(rej)[:180]}",
                )
                lessons_added += 1
        storage.update_worker_state(last_monitor_at=now)
        res = {"kind": "submissions", "via": "chrome_mcp", "updated": updated, "lessons_added": lessons_added}
        storage.log_activity("chrome_mcp", "submissions_snapshot_ingested", res)
        return res

    if kind == "balances":
        entries = payload.get("entries", []) if isinstance(payload, dict) else payload
        if not isinstance(entries, list):
            raise ValueError("Balances snapshot must be a list or {'entries': [...]}")
        with storage.transaction() as conn:
            existing_refs = {
                r["external_ref"]
                for r in conn.execute("SELECT external_ref FROM revenue_ledger WHERE external_ref IS NOT NULL").fetchall()
            }
        recorded = 0
        skipped_duplicates = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            ext_ref = entry.get("external_ref")
            if ext_ref and ext_ref in existing_refs:
                skipped_duplicates += 1
                continue
            storage.record_revenue_entry(
                entry_type=str(entry.get("entry_type") or "chrome_mcp_balance_sync"),
                stage=str(entry["stage"]),
                amount_usd=float(entry["amount_usd"]),
                fee_usd=float(entry.get("fee_usd") or 0.0),
                campaign_id=entry.get("campaign_id"),
                submission_id=entry.get("submission_id"),
                external_ref=str(ext_ref) if ext_ref else None,
                note=str(entry.get("note") or "Synced via Chrome MCP from logged-in browser"),
            )
            if ext_ref:
                existing_refs.add(str(ext_ref))
            recorded += 1
        res = {
            "kind": "balances",
            "via": "chrome_mcp",
            "recorded": recorded,
            "skipped_duplicates": skipped_duplicates,
        }
        storage.log_activity("chrome_mcp", "balances_snapshot_ingested", res)
        return res

    raise ValueError(f"Unsupported snapshot kind '{kind}'. Use: campaigns, submissions, balances")


def load_snapshot_file(file_path: str | Path) -> dict[str, Any] | list[Any]:
    return json.loads(Path(file_path).read_text(encoding="utf-8"))
