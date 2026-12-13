"""Safety & Approval Policy Guard for Whop Hunter.

Enforces strict human-in-the-loop approval gates before:
- Publishing content publicly for the first time
- Accepting binding terms or purchases
- Spending money
- Changing account security settings
- Performing irreversible account actions

Routine publishing may operate autonomously ONLY after the user explicitly configures
an authorized publishing policy and grants platform-level consent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .config import Config
from .storage import Storage


SENSITIVE_ACTION_TYPES = {
    "first_public_post": "safety.require_approval_first_public_post",
    "public_post": "safety.require_approval_first_public_post",
    "binding_terms": "safety.require_approval_binding_terms",
    "spend_money": "safety.require_approval_spending",
    "security_change": "safety.require_approval_security_changes",
    "irreversible_action": "safety.require_approval_irreversible_actions",
}


@dataclass
class PolicyDecision:
    allowed: bool
    requires_user_approval: bool
    reason: str
    action_type: str
    target_ref: str


class ApprovalPolicyGuard:
    """Evaluates and records explicit user approvals for sensitive operations."""

    def __init__(self, config: Config, storage: Storage) -> None:
        self.config = config
        self.storage = storage

    def check_action(
        self,
        action_type: str,
        target_ref: str,
        *,
        platform: str | None = None,
        qc_passed: bool = True,
    ) -> PolicyDecision:
        """Return whether an action is permitted or blocked awaiting user approval."""
        if action_type in ("binding_terms", "spend_money", "security_change", "irreversible_action"):
            cfg_key = SENSITIVE_ACTION_TYPES[action_type]
            if self.config.get(cfg_key, True) and not self.storage.has_approval(action_type, target_ref):
                return PolicyDecision(
                    allowed=False,
                    requires_user_approval=True,
                    reason=f"Action '{action_type}' on '{target_ref}' requires explicit user approval.",
                    action_type=action_type,
                    target_ref=target_ref,
                )
            return PolicyDecision(
                allowed=True,
                requires_user_approval=False,
                reason=f"Explicit approval found for '{action_type}' on '{target_ref}'.",
                action_type=action_type,
                target_ref=target_ref,
            )

        if action_type in ("first_public_post", "public_post"):
            if self.config.get("safety.autonomous_publishing.require_qc_pass", True) and not qc_passed:
                return PolicyDecision(
                    allowed=False,
                    requires_user_approval=False,
                    reason="Publishing blocked: deliverable did not pass automated Quality Control.",
                    action_type=action_type,
                    target_ref=target_ref,
                )

            published_so_far = self.storage.count_published_submissions()
            is_first_post = published_so_far == 0

            # First-ever public post ALWAYS requires explicit approval unless already granted
            if is_first_post and self.config.get("safety.require_approval_first_public_post", True):
                if not self.storage.has_approval("first_public_post", target_ref):
                    return PolicyDecision(
                        allowed=False,
                        requires_user_approval=True,
                        reason=(
                            "First-time public publishing requires explicit user approval. "
                            "Run `whop-hunter approve --action first_public_post --target "
                            f"{target_ref}` or confirm in chat before publishing."
                        ),
                        action_type="first_public_post",
                        target_ref=target_ref,
                    )
                return PolicyDecision(
                    allowed=True,
                    requires_user_approval=False,
                    reason="First-time public post explicitly approved by user.",
                    action_type="first_public_post",
                    target_ref=target_ref,
                )

            # Subsequent routine posts: check explicit autonomous publishing policy OR single approval
            if self.storage.has_approval("public_post", target_ref):
                return PolicyDecision(
                    allowed=True,
                    requires_user_approval=False,
                    reason=f"Explicit approval recorded for post '{target_ref}'.",
                    action_type="public_post",
                    target_ref=target_ref,
                )

            auto_enabled = bool(self.config.get("safety.autonomous_publishing.enabled", False))
            allowed_platforms = [
                str(p).lower() for p in (self.config.get("safety.autonomous_publishing.allowed_platforms", []) or [])
            ]
            plat = (platform or "").lower()
            if auto_enabled and plat and plat in allowed_platforms:
                # Enforce daily per-platform posting cap to prevent spam / account bans
                cap = int(self.config.get("safety.autonomous_publishing.max_posts_per_day_per_platform", 3))
                today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                todays_posts = [
                    s
                    for s in self.storage.list_submissions(limit=200)
                    if s["platform"].lower() == plat
                    and str(s.get("submitted_at") or "").startswith(today_prefix)
                ]
                if len(todays_posts) >= cap:
                    return PolicyDecision(
                        allowed=False,
                        requires_user_approval=True,
                        reason=f"Daily autonomous posting cap reached for {plat} ({len(todays_posts)}/{cap}).",
                        action_type="public_post",
                        target_ref=target_ref,
                    )
                return PolicyDecision(
                    allowed=True,
                    requires_user_approval=False,
                    reason=f"Permitted under user-authorized autonomous publishing policy for '{plat}'.",
                    action_type="public_post",
                    target_ref=target_ref,
                )

            return PolicyDecision(
                allowed=False,
                requires_user_approval=True,
                reason=(
                    f"Autonomous publishing is not enabled for platform '{plat or 'unknown'}'. "
                    "Explicit user approval required before publishing."
                ),
                action_type="public_post",
                target_ref=target_ref,
            )

        return PolicyDecision(
            allowed=True,
            requires_user_approval=False,
            reason=f"Non-sensitive action '{action_type}' permitted.",
            action_type=action_type,
            target_ref=target_ref,
        )

    def grant_approval(
        self,
        action_type: str,
        target_ref: str,
        *,
        approved_by: str = "user",
        scope: str = "single",
        details: dict[str, Any] | None = None,
    ) -> int:
        aid = self.storage.record_approval(
            action_type=action_type,
            target_ref=target_ref,
            approved=True,
            approved_by=approved_by,
            scope=scope,
            details=details,
        )
        self.storage.log_activity(
            "safety",
            "approval_granted",
            {"approval_id": aid, "action_type": action_type, "target_ref": target_ref, "scope": scope},
        )
        return aid
