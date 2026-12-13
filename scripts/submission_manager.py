#!/usr/bin/env python3
"""Submission Manager, Metadata Generator, SLA Validator, and Rejection Analyzer.

Workflow:
1. Validate campaign rules and deliverable QC status.
2. Prevent duplicate submissions of identical content hashes within a campaign.
3. Generate platform-tailored captions, descriptions, and metadata.
4. Enforce ApprovalPolicyGuard before any public submission.
5. Verify Content Rewards' 30-minute post-to-submit SLA.
6. Record submission IDs, post URLs, timestamps, and monitor approval/rejection status.
7. Analyze rejected submissions and persist remediation rules into lessons_learned.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from whop_hunter.ai_provider import AIProviderRouter
from whop_hunter.config import Config
from whop_hunter.safety import ApprovalPolicyGuard
from whop_hunter.storage import Storage, utc_now

logger = logging.getLogger("whop_hunter.submission")

URL_VALID_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)

REJECTION_REMEDIATION_RULES: list[tuple[tuple[str, ...], str, str]] = [
    (
        ("watermark", "tiktok logo", "capcut", "end card"),
        "watermark_violation",
        "Export clean 9:16 master from FFmpeg with zero platform watermarks or third-party editor end-cards.",
    ),
    (
        ("late", "30 min", "30-min", "window", "expired link"),
        "late_submission_sla",
        "Submit the live social post URL to Content Rewards immediately (strictly within 30 minutes of publishing).",
    ),
    (
        ("unlinked", "account not connected", "wrong account"),
        "account_linking",
        "Verify the publishing TikTok/Instagram/YouTube/X account is actively linked in Content Rewards before posting.",
    ),
    (
        ("brief", "guideline", "hashtag", "mention", "tag", "requirement"),
        "brief_compliance",
        "Add mandatory brief keywords, required @mentions, and hashtags into pre-submission compliance validator.",
    ),
    (
        ("bot", "fake", "non-organic", "fraud", "suspicious"),
        "organic_integrity",
        "Never use engagement pods or view-boosting services; verify organic-only distribution and review appeal evidence.",
    ),
    (
        ("audio", "caption", "subtitle", "blurry", "quality", "crop"),
        "production_quality",
        "Tighten QC thresholds: enforce 1080x1920 resolution, -14 LUFS audio normalization, and synchronized safe-zone subtitles.",
    ),
]


def check_30_min_sla(posted_at: str | None, submitted_at: str | None) -> tuple[bool | None, float | None]:
    """Verify whether a post URL was submitted within Content Rewards' 30-minute SLA."""
    if not posted_at or not submitted_at:
        return None, None
    try:
        p_dt = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
        s_dt = datetime.fromisoformat(submitted_at.replace("Z", "+00:00"))
        delta_min = (s_dt - p_dt).total_seconds() / 60.0
        return (0.0 <= delta_min <= 30.0), round(delta_min, 2)
    except ValueError:
        return None, None


class SubmissionManager:
    """Manages deliverable validation, approval enforcement, submission tracking, and rejection learning."""

    def __init__(
        self,
        config: Config,
        storage: Storage,
        ai_router: AIProviderRouter | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.ai_router = ai_router or AIProviderRouter(config)
        self.guard = ApprovalPolicyGuard(config, storage)

    def generate_metadata(
        self,
        campaign: dict[str, Any],
        deliverable: dict[str, Any],
        platform: str,
    ) -> dict[str, Any]:
        """Generate platform-ready caption, title, description, and hashtags."""
        meta = deliverable.get("metadata") or {}
        cand = meta.get("candidate") or {}
        topic = cand.get("topic") or campaign.get("name") or "Featured Clip"
        hook = cand.get("hook") or topic
        creator = str(campaign.get("creator") or "Creator").strip()
        clean_tag = re.sub(r"[^A-Za-z0-9]", "", creator) or "Clips"

        fallback_caption = f"{hook[:120]}\n\n#{clean_tag} #shorts #viral"
        ai_resp = self.ai_router.complete(
            tier="creative",
            system_prompt=(
                "Write a short, punchy, authentic social media caption strictly aligned with the campaign brief. "
                "Do not make false claims or add unrelated spam tags. Return plain text caption only."
            ),
            user_prompt=(
                f"Platform: {platform}\nCampaign: {campaign.get('name')}\nCreator: {creator}\n"
                f"Topic/Hook: {hook}\nBrief: {campaign.get('description', '')[:800]}"
            ),
        )
        caption = ai_resp.text if (not ai_resp.fallback_used and ai_resp.text) else fallback_caption

        return {
            "platform": platform.lower(),
            "title": str(topic)[:95],
            "caption": caption,
            "description": f"{topic} — {campaign.get('name')}",
            "hashtags": [f"#{clean_tag}", f"#{platform.lower()}clips"],
            "campaign_url": campaign.get("url"),
            "submission_instructions": campaign.get("submission_instructions", ""),
            "lessons_applied": [l["remediation"] for l in self.storage.list_lessons(limit=5)],
        }

    def prepare_submission(
        self,
        *,
        campaign_id: int,
        deliverable_id: int,
        platform: str,
    ) -> dict[str, Any]:
        """Validate a deliverable and prepare a submission package ready for approval/publishing."""
        campaign = self.storage.get_campaign(campaign_id)
        if not campaign:
            raise ValueError(f"Campaign {campaign_id} not found")
        deliverable = self.storage.get_deliverable(deliverable_id)
        if not deliverable:
            raise ValueError(f"Deliverable {deliverable_id} not found")

        errors: list[str] = []
        if not deliverable["qc_passed"]:
            errors.append("Deliverable has not passed automated Quality Control.")
        if not Path(deliverable["file_path"]).exists():
            errors.append(f"Deliverable file missing on disk: {deliverable['file_path']}")

        allowed_plats = [p.lower() for p in (campaign.get("required_platforms") or [])]
        plat = platform.lower()
        if allowed_plats and plat not in allowed_plats and "other" not in allowed_plats:
            errors.append(f"Platform '{plat}' is not in campaign's accepted platforms: {allowed_plats}")

        if self.storage.has_duplicate_deliverable(campaign_id, deliverable["content_hash"]):
            errors.append("Duplicate content hash detected: this exact deliverable was already submitted to this campaign.")

        if errors:
            return {"prepared": False, "errors": errors}

        metadata = self.generate_metadata(campaign, deliverable, plat)
        sub_id = self.storage.create_submission(
            campaign_id=campaign_id,
            deliverable_id=deliverable_id,
            platform=plat,
            caption=metadata["caption"],
            metadata=metadata,
            status="prepared",
        )
        self.storage.log_activity(
            "submission",
            "submission_prepared",
            {"submission_id": sub_id, "campaign_id": campaign_id, "deliverable_id": deliverable_id, "platform": plat},
        )
        return {
            "prepared": True,
            "submission_id": sub_id,
            "platform": plat,
            "metadata": metadata,
        }

    def submit_deliverable(
        self,
        *,
        submission_id: int,
        post_url: str,
        external_submission_id: str | None = None,
        posted_at: str | None = None,
    ) -> dict[str, Any]:
        """Validate approval policy and 30-min SLA, then record a live campaign submission."""
        sub = self.storage.get_submission(submission_id)
        if not sub:
            raise ValueError(f"Submission {submission_id} not found")
        if not URL_VALID_RE.match(post_url.strip()):
            raise ValueError(f"Invalid post URL: {post_url}")

        deliverable = self.storage.get_deliverable(sub["deliverable_id"]) if sub.get("deliverable_id") else None
        qc_ok = deliverable["qc_passed"] if deliverable else True

        if deliverable and self.storage.has_duplicate_deliverable(
            sub["campaign_id"], deliverable["content_hash"], exclude_submission_id=submission_id
        ):
            return {
                "submitted": False,
                "blocked": True,
                "reason": "Duplicate submission blocked: identical deliverable hash already submitted for this campaign.",
            }

        target_ref = f"submission:{submission_id}"
        decision = self.guard.check_action(
            "public_post",
            target_ref,
            platform=sub["platform"],
            qc_passed=qc_ok,
        )
        if not decision.allowed:
            self.storage.log_activity(
                "submission",
                "submission_blocked_by_policy",
                {"submission_id": submission_id, "reason": decision.reason},
                level="WARNING",
            )
            return {
                "submitted": False,
                "blocked": True,
                "requires_user_approval": decision.requires_user_approval,
                "action_type": decision.action_type,
                "target_ref": decision.target_ref,
                "reason": decision.reason,
            }

        submitted_at = utc_now()
        sla_ok, delta_min = check_30_min_sla(posted_at, submitted_at)
        warnings: list[str] = []
        if sla_ok is False:
            warnings.append(
                f"Post-to-submit elapsed time ({delta_min:.1f} min) exceeded Content Rewards' 30-minute SLA window."
            )

        self.storage.update_submission(
            submission_id,
            status="pending_review",
            post_url=post_url.strip(),
            external_submission_id=external_submission_id or f"sub_{submission_id}_{int(datetime.now(timezone.utc).timestamp())}",
            submitted_at=submitted_at,
            sla_within_30_min=sla_ok,
        )
        self.storage.log_activity(
            "submission",
            "submission_recorded",
            {
                "submission_id": submission_id,
                "post_url": post_url.strip(),
                "platform": sub["platform"],
                "sla_within_30_min": sla_ok,
                "warnings": warnings,
            },
        )
        return {
            "submitted": True,
            "submission_id": submission_id,
            "status": "pending_review",
            "submitted_at": submitted_at,
            "sla_within_30_min": sla_ok,
            "warnings": warnings,
        }

    def update_status(
        self,
        *,
        submission_id: int,
        status: str,
        views_count: int | None = None,
        rejection_reason: str | None = None,
    ) -> dict[str, Any]:
        """Update submission review status, detect rejections, and record actionable lessons."""
        valid = {"prepared", "submitted", "pending_review", "approved", "rejected", "flagged", "overdue", "paid"}
        if status not in valid:
            raise ValueError(f"Invalid submission status '{status}'. Allowed: {sorted(valid)}")

        sub = self.storage.get_submission(submission_id)
        if not sub:
            raise ValueError(f"Submission {submission_id} not found")

        self.storage.update_submission(
            submission_id,
            status=status,
            views_count=views_count,
            rejection_reason=rejection_reason,
        )

        lesson_recorded: dict[str, Any] | None = None
        if status == "rejected" and rejection_reason:
            category, remediation = self.analyze_rejection(rejection_reason)
            lid = self.storage.record_lesson(
                campaign_id=sub["campaign_id"],
                submission_id=submission_id,
                category=category,
                rejection_reason=rejection_reason,
                remediation=remediation,
            )
            lesson_recorded = {
                "lesson_id": lid,
                "category": category,
                "remediation": remediation,
            }

        self.storage.log_activity(
            "submission",
            f"submission_status_{status}",
            {
                "submission_id": submission_id,
                "views_count": views_count,
                "rejection_reason": rejection_reason,
                "lesson": lesson_recorded,
            },
            level="WARNING" if status in ("rejected", "flagged", "overdue") else "INFO",
        )
        return {
            "submission_id": submission_id,
            "status": status,
            "views_count": views_count if views_count is not None else sub["views_count"],
            "lesson_recorded": lesson_recorded,
        }

    def analyze_rejection(self, rejection_reason: str) -> tuple[str, str]:
        """Classify rejection reason and generate concrete remediation guidance."""
        low = rejection_reason.lower()
        for keywords, category, remediation in REJECTION_REMEDIATION_RULES:
            if any(k in low for k in keywords):
                return category, remediation

        ai_resp = self.ai_router.complete(
            tier="reasoning",
            system_prompt='Classify the rejection reason and return JSON: {"category": str, "remediation": str}.',
            user_prompt=f"Rejection reason: {rejection_reason}",
            expect_json=True,
        )
        if not ai_resp.fallback_used and ai_resp.text:
            parsed = self.ai_router.parse_json_safely(ai_resp.text)
            if isinstance(parsed, dict) and parsed.get("remediation"):
                return str(parsed.get("category", "other")), str(parsed["remediation"])

        return (
            "general_brief_mismatch",
            f"Review campaign brief carefully and add automated pre-flight check addressing: {rejection_reason[:160]}",
        )

    def monitor_summary(self) -> dict[str, Any]:
        """Summarize active, pending, approved, rejected, and flagged submissions."""
        subs = self.storage.list_submissions(limit=500)
        by_status: dict[str, int] = {}
        total_views = 0
        for s in subs:
            st = s["status"]
            by_status[st] = by_status.get(st, 0) + 1
            total_views += int(s.get("views_count") or 0)
        now = utc_now()
        self.storage.update_worker_state(last_monitor_at=now)
        return {
            "checked_at": now,
            "total_submissions": len(subs),
            "by_status": by_status,
            "total_tracked_views": total_views,
            "recent_lessons": self.storage.list_lessons(limit=10),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Whop Hunter — Submission Manager")
    parser.add_argument("--config", help="Path to YAML config file")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Validate deliverable and prepare metadata")
    p_prep.add_argument("--campaign-id", type=int, required=True)
    p_prep.add_argument("--deliverable-id", type=int, required=True)
    p_prep.add_argument("--platform", required=True)

    p_sub = sub.add_parser("submit", help="Record live submission URL (enforces approval policy)")
    p_sub.add_argument("--submission-id", type=int, required=True)
    p_sub.add_argument("--post-url", required=True)
    p_sub.add_argument("--posted-at", default=None)
    p_sub.add_argument("--external-id", default=None)

    p_upd = sub.add_parser("update", help="Update submission approval/views/rejection status")
    p_upd.add_argument("--submission-id", type=int, required=True)
    p_upd.add_argument("--status", required=True)
    p_upd.add_argument("--views", type=int, default=None)
    p_upd.add_argument("--rejection-reason", default=None)

    sub.add_parser("monitor", help="Show submission monitoring summary")

    args = parser.parse_args(argv)
    cfg = Config.load(args.config)
    cfg.ensure_dirs()
    storage = Storage(cfg.get("storage.db_path"))
    mgr = SubmissionManager(cfg, storage)

    if args.cmd == "prepare":
        res = mgr.prepare_submission(
            campaign_id=args.campaign_id,
            deliverable_id=args.deliverable_id,
            platform=args.platform,
        )
    elif args.cmd == "submit":
        res = mgr.submit_deliverable(
            submission_id=args.submission_id,
            post_url=args.post_url,
            posted_at=args.posted_at,
            external_submission_id=args.external_id,
        )
    elif args.cmd == "update":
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


if __name__ == "__main__":
    raise SystemExit(main())
