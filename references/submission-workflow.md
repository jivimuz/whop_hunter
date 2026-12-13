# Content Publishing & Submission Workflow Reference

Implemented in `scripts/submission_manager.py` (`SubmissionManager`).

## End-to-End Submission Lifecycle
1. **Pre-Flight Validation (`prepare_submission`)**:
   - Verifies deliverable passed Quality Control (`qc_passed == True`) and exists on disk.
   - Confirms target platform is accepted by the campaign (`tiktok`, `instagram`, `youtube`, `x`, etc.).
   - Checks SHA-256 content hash against prior non-rejected submissions for the same campaign to prevent prohibited duplicate submissions.
2. **Metadata Generation**:
   - Produces platform-tailored title, caption, description, hashtags, and injects recent `lessons_learned` reminders from prior rejections.
3. **Approval Policy Gate**:
   - Checks `ApprovalPolicyGuard` (`scripts/whop_hunter/safety.py`).
   - Blocks first-time public posting unless explicitly approved (`whop-hunter approve --action first_public_post --target submission:<id>`).
   - After explicit opt-in of `safety.autonomous_publishing`, enforces allowed platform list, QC pass requirement, and daily per-platform posting cap.
4. **30-Minute Submission SLA Check**:
   - Content Rewards requires submitting a live social post URL **within 30 minutes of publishing** from a linked social account. `check_30_min_sla()` flags any late submission immediately.
5. **Monitoring & Rejection Feedback Loop**:
   - Tracks statuses: `prepared -> submitted / pending_review -> approved | rejected | flagged | overdue | paid`.
   - When a submission is `rejected` with a written reason, `analyze_rejection()` classifies the root cause (e.g., `watermark_violation`, `late_submission_sla`, `account_linking`, `brief_compliance`, `organic_integrity`, `production_quality`) and writes a concrete remediation rule into `lessons_learned`.

## Strict Anti-Abuse Rules
- Never fabricate engagement, views, comments, or likes.
- Never use bots, fake accounts, or view-manipulation services (Content Rewards flags non-organic views and bans linked accounts).
- Never bypass platform OAuth, login walls, or CAPTCHAs.
