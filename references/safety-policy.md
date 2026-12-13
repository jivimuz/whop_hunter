# Safety, Compliance & Approval Policy Reference

Implemented in `scripts/whop_hunter/safety.py` (`ApprovalPolicyGuard`).

## 1. Autonomous vs. Approval-Gated Actions

### Permitted Autonomously (Read / Local Production)
- Discovering publicly listed campaigns and analyzing/scoring opportunities.
- Downloading explicitly campaign-authorized source footage.
- Transcribing, selecting clips, editing 9:16 videos, generating captions/thumbnails/research briefs.
- Running Quality Control checks and preparing submission packages locally.
- Monitoring existing submission statuses and syncing read-only payout records.

### ALWAYS Requires Explicit User Approval
1. **First-time public publishing** (`first_public_post`).
2. **Accepting binding terms, contracts, or purchases** (`binding_terms`).
3. **Spending money** (`spend_money`).
4. **Changing account security settings** (`security_change`).
5. **Performing irreversible account actions** (`irreversible_action`).

Routine publishing may run autonomously **only** after the user explicitly enables `safety.autonomous_publishing.enabled: true` in their config, lists `allowed_platforms`, and grants approval. Daily per-platform posting caps remain enforced at all times.

## 2. Credential & Data Protection
- Never hardcode API keys or secrets in code, YAML templates, or Git repositories.
- Read credentials strictly from environment variables (`WHOP_API_KEY`, `WHOP_WEBHOOK_SECRET`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OMNIROUTE_API_KEY`, `OPENAI_API_KEY`).
- Default Whop API environment to `sandbox` unless `WHOP_ENVIRONMENT=production` is explicitly set.
- Enforce `0700` permissions on `~/.whop-hunter` data directory and `0600` on user config files.

## 3. Platform & Copyright Compliance
- Respect Whop Developer Terms, Content Rewards Creator Terms, and each social platform's Terms of Service.
- Never bypass authentication, CAPTCHAs, paywalls, or anti-bot checks.
- Only clip/edit content explicitly authorized by the campaign brief.
- Never fabricate engagement, views, or competition metrics; never count estimated rewards as actual received income.
