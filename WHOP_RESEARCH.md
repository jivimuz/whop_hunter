# Whop & Content Rewards Ecosystem Research (December 2026)

> **Research Date:** December 13, 2026  
> **Sources Verified:** `docs.whop.com`, `contentrewards.com`, `whop.com/contentrewards`, `github.com/whopio/whopsdk-python`, `code.claude.com/docs/en/skills`, Antigravity Customization Guide.

---

## 1. Executive Summary: The 2026 Whop / Content Rewards Split

A critical finding of this investigation is the structural split between **Whop** and **Content Rewards**:

1. **Content Rewards (`https://contentrewards.com`)** — Originally launched inside Whop in late 2024 ("Whop Content Rewards" / "Whop Clips"), Content Rewards spun out into an independent company (**Content Rewards Inc.**, Delaware, incorporated June 5, 2025) and launched its standalone creator marketplace at `https://contentrewards.com` in August 2026. It also remains embedded as a 3rd-party Whop App inside Whop communities (`https://whop.com/contentrewards/`).
   - **Owns:** Public campaign discovery (`https://contentrewards.com/c/discover`), campaign briefs (`https://contentrewards.com/c/campaigns/<uuid>`), creator joining, asset packs/reference materials, social account linking (TikTok, Instagram, YouTube, X), clip URL submission, view verification, bot/fraud scoring, brand review queues, and creator earnings balances.
2. **Whop (`https://whop.com` / `https://api.whop.com/api/v1`)** — Operates as the **payment processor, balance wallet, KYC/identity verification layer, membership platform, and payout rail**.
   - **Owns:** `Whop Balance`, withdrawals to bank/PayPal/crypto/wallets, KYC verification, developer API v1, webhooks, and Whop communities/memberships where creators may also run private bounty or rewards programs.

**Architectural Consequence for Whop Hunter:**  
A real, non-faked Whop Hunter agent **must integrate both layers cleanly**:
- **Whop Official API v1 Adapter** — Official REST integration for account identity, memberships, ledger/balances, payouts tracking, file uploads, and webhook verification (supports both Sandbox and Production).
- **Content Rewards Discovery & Campaign Adapter** — Parses publicly visible campaign listings from `contentrewards.com/c/discover` and campaign detail pages, supports authorized JSON/CSV/manual campaign imports, and provides Playwright-assisted browser workflow recipes (never bypassing auth, CAPTCHA, or paywalls) for user-authenticated actions like joining campaigns, downloading locked asset packs, and submitting posted URLs.

---

## 2. Whop Official Developer API (v1)

### 2.1 Environments
| Attribute | Sandbox (Build & Test) | Production (Live Money) |
| --- | --- | --- |
| Dashboard | `https://sandbox.whop.com` | `https://whop.com` |
| Developer Keys & Webhooks | `https://sandbox.whop.com/dashboard/developer` | `https://whop.com/dashboard/developer` |
| API Base URL | `https://sandbox-api.whop.com/api/v1` | `https://api.whop.com/api/v1` |
| SDK Environment | `sandbox` | `production` |

> **Safety Rule:** Sandbox and production keys look identical. Never mix environments, keys, or webhook secrets. Default to `sandbox` unless `WHOP_ENVIRONMENT=production` is explicitly configured.

### 2.2 Authentication & Scoping
- **Account API Key (`WHOP_API_KEY`)**: Sent as `Authorization: Bearer <key>`. Server-side only; never exposed to clients or repositories.
- **OAuth Tokens**: User-authorized tokens representing a Whop user with narrowed scopes.
- **Account-Scoped User Tokens / Access Tokens / Iframe User Tokens**: Used for embedded Whop Apps.
- **Official Python SDK**: `whop-sdk` (`github.com/whopio/whopsdk-python`). Note: the SDK intentionally does not implicitly read environment variables — keys must be explicitly passed from secure config/env.
- **HTTP Client Compatibility**: Standard REST calls with `Authorization: Bearer <key>`, `Api-Version-Date` header pinning (e.g., `2026-08-14`), and `Idempotency-Key` header on `POST` mutations.

### 2.3 Rate Limits & Reliability
- **Rate Limit:** `600 requests per minute`, tracked per API operation and per credential. Exceeding returns `HTTP 429`.
- **Idempotency:** Supported on `POST` requests via idempotency keys to prevent duplicate payouts or mutations on retry.
- **Pagination:** Cursor/page-based pagination on list endpoints.

### 2.4 Verified API v1 Endpoints Relevant to Whop Hunter
Whop Hunter **only** uses documented Whop API v1 endpoints — never fabricated endpoints:

| Domain | Endpoints | Whop Hunter Use Case |
| --- | --- | --- |
| **Accounts** | `GET /accounts`, `GET /accounts/{id}`, `GET /accounts/{account_id}/fees`, `GET /accounts/{account_id}/reserves` | Verify connected account status, fee schedule, and reserves. |
| **Payouts & Ledger** | `GET /payouts`, `GET /payouts/{id}`, `GET /payouts/methods`, `GET /ledger_accounts/{id}` | Track cleared Whop Balance and **actual completed bank/wallet payouts** (never conflated with estimated earnings). |
| **Memberships** | `GET /memberships`, `GET /memberships/{id}` | Verify which Whop communities/hubs the user belongs to for eligibility checks. |
| **Payments / Transfers** | `GET /payments`, `GET /transfers` | Reconcile incoming transfers and revenue history. |
| **Webhooks** | `GET /webhooks`, `POST /webhooks`, `PATCH /webhooks/{id}`, `POST /webhooks/{id}/test`, `GET /webhooks/{id}/deliveries` | Real-time payout and balance notifications. |

### 2.5 Webhooks (Standard Webhooks v1)
- Legacy v2 and v5 webhook formats were sunset on **December 6, 2026**. Only **v1** is supported.
- **Signing Spec:** HMAC-SHA256 over `{webhook-id}.{webhook-timestamp}.{raw_body}` using the **raw UTF-8 bytes** of the `ws_...` secret (do **not** strip `ws_` and do **not** base64-decode it). Header format: `webhook-signature: v1,<base64_hmac>`.
- **Replay Protection:** Reject timestamps older than 5 minutes (300 seconds).
- **Idempotency:** Deduplicate using `webhook-id`. Respond `2xx` within 5 seconds; Whop retries 12 times over ~71 hours.
- **Key Events for Revenue Tracking:**
  - `payout.created`, `payout.updated`, `payout.reversed`
  - `ledger_account.funds_available`, `financial_activity.funds_available`
  - `transfer.created`, `transfer.completed`, `transfer.failed`
  - `membership.activated`, `membership.updated`
  - `entry.created`, `entry.approved`, `entry.denied`

---

## 3. Content Rewards Campaign Ecosystem

### 3.1 Campaign Types Observed on Live Discover (`contentrewards.com/c/discover`)
Verified from live public campaign listings on December 13, 2026:
1. **Content Clipping** (dominant volume): Turn creator/brand long-form content (podcasts, gaming VODs, sports matches, trailers, livestreams, interviews) into 8–60s vertical shorts (9:16) for TikTok, Instagram Reels, YouTube Shorts, and X.
2. **User-Generated Content (UGC)**: Original short-form videos, product showcases, testimonials, split-screen UGC, or hopecore/meme edits featuring a brand.
3. **Repository / Drive Edits & Reposts**: Brands supply Google Drive/Dropbox footage packs, audio tracks, logos, and hook lists for creators to edit and distribute.
4. **Non-Video Digital / Community Tasks**: On Whop communities outside Content Rewards, creators may run copywriting, graphic design (thumbnails/banners), research, or social post bounties.

### 3.2 Payment Models & Real Fee Math
| Payment Model | How It Works | Typical Range (2026 Data) | Content Rewards Creator Fee |
| --- | --- | --- | --- |
| **CPM (Per 1K Views)** | Pays per 1,000 approved organic views, subject to `min_payout` (review threshold) and `max_payout` (cap per clip). Settled in 7-day earning rounds + 3-day hold. | \$0.30 – \$5.00 / 1K (median ~\$1.30/1K; 76% between \$1–\$2) | **10%** (7% on legacy carried-over campaigns) |
| **Pool Split** | Fixed budget pool (e.g., \$5K–\$30K) split proportionally across creators by share of approved views. | \$5,000 – \$30,000 total pool | 10% |
| **Per-Post (Flat Fee)** | Fixed payout per approved post (often with minimum view gate). | Varies by campaign | **10%** if budget < \$5,000; **0%** if budget >= \$5,000 |
| **Retainer** | Recurring fixed payout for agreed posting cadence. | Varies by brand | **10%** if budget < \$5,000; **0%** if budget >= \$5,000 |
| **Optional Flat Bonus** | Added on top of CPM for every approved submission. | e.g., +\$10 per approved clip | Applied per campaign terms |

### 3.3 Payout Lifecycle States (Strict Accounting Distinction)
Whop Hunter MUST NEVER conflate these stages:
1. **Estimated (`estimated`)** — Projected revenue based on observed views × CPM (not approved, \$0 guaranteed).
2. **Pending Review / Queued (`pending_review` / `queued`)** — Submitted clip awaiting brand approval or inside the 7-day earning round / 3-day hold.
3. **Approved (`approved`)** — Brand approved the submission; earnings credited after Content Rewards fee (10% / 7% / 0%).
4. **Cleared CR Balance (`cleared_cr`)** — Available to withdraw from Content Rewards to Whop Balance (min \$1, \$0 CR fee).
5. **Completed Payout (`paid_out`)** — Withdrawn via Whop Balance to Bank/PayPal/Wallet (confirmed via Whop API `/payouts` or manual ledger entry).

### 3.4 Submission Mechanics & Rejection Risks
Verified from Content Rewards Creator Documentation:
- **30-Minute Submission Window:** Clips must be posted to a **linked** social account (TikTok, Instagram, YouTube, X) and the live post URL submitted inside Content Rewards **within 30 minutes of posting**.
- **Minimum Payout Gate:** A clip only enters the brand's review queue once its view count reaches the campaign's `min_payout` (e.g., \$5.00 at \$1.75/1K = ~2,858 views).
- **Top Rejection Causes:**
  1. Ignoring brief requirements (wrong topic, missing required hashtags/tags/mentions, wrong duration, missing brand logo/CTA).
  2. Platform or editor watermarks (TikTok logo on Reels, CapCut end-card, third-party watermark).
  3. Unlinked social account or late URL submission (>30 minutes after posting).
  4. Duplicate reposts or misleading edits / out-of-context distortion.
  5. Bot/non-organic view flags (Content Rewards assigns every submission a bot score; flagged payouts become `Blocked`; confirmed fraud forfeits unpaid balances and bans linked accounts).
- **Review Deadlines & Overdue Queues:** Campaigns with excessive overdue reviews may pause accepting new clips.
- **Appeals:** Every rejection includes a written reason; creators get one appeal per rejected clip.

---

## 4. Technical Limitations & Compliance Boundaries

| Area | Reality / Limitation | Whop Hunter Strategy |
| --- | --- | --- |
| **Campaign Discovery API** | Neither Whop API v1 nor Content Rewards offers an official public REST API for listing Content Rewards campaigns. | Support 3 transparent discovery modes: (1) Public Discover web parser (`contentrewards.com/c/discover`), (2) Structured JSON/YAML campaign feed import, (3) Authorized Playwright browser snapshot. Respect rate limits & robots/ToS; never scrape private/logged-in-only pages without user authorization. |
| **Joining & Locked Assets** | Reference files ("Visible once you join") require a signed-in Content Rewards session. | Never bypass auth or CAPTCHAs. Pause and prompt user or execute via user-authorized interactive session; support local drop-in of downloaded authorized asset packs. |
| **Social Publishing** | TikTok, Instagram, YouTube, and X each have strict OAuth/API publishing quotas and anti-automation rules. | Prepare full upload-ready packages (9:16 MP4, captions, hashtags, thumbnail, metadata). Support official API adapters (e.g., YouTube Data API v3) and require **explicit user approval** before any first-time public post or binding submission. |
| **Browser Automation** | Cloud/headless environments may trigger anti-bot challenges or require 2FA/KYC. | Treat browser automation strictly as an optional user-authorized fallback; immediately halt and notify the user if login, 2FA, CAPTCHA, or payment consent is encountered. |
| **Competition & Approval Data** | Discover cards expose `budget_spent`, `budget_total`, `cpm`, and `participants/clips_count`, but NOT historical approval rates. | Never fabricate approval probabilities. Derive acceptance estimates transparently from observable evidence (brief clarity, creator verification badge, budget utilization, user's own historical approval rate in SQLite) and label every estimate explicitly with its evidence. |

---

## 5. Agent Skills & Marketplace Specification (2026)

- **Open Agent Skills Standard (`SKILL.md`)**: YAML frontmatter with `name` (lowercase hyphenated, matching folder name) and `description` (third-person trigger description). Progressive disclosure: concise `SKILL.md` linking to `references/`, `scripts/`, and `resources/`.
- **Claude Code Compatibility**:
  - Locations: `.claude/skills/whop-hunter/SKILL.md` (project), `~/.claude/skills/whop-hunter/SKILL.md` (personal), or plugin bundle (`.claude-plugin/plugin.json` + `.claude-plugin/marketplace.json`).
  - Folder/name becomes `/whop-hunter` slash command automatically; supports subcommand arguments (`/whop-hunter discover`, `/whop-hunter clip`, etc.).
- **Google Antigravity Compatibility**:
  - Locations: `.agents/skills/whop-hunter/SKILL.md` (workspace) or `~/.gemini/config/skills/whop-hunter/SKILL.md` (global).
  - Discovered automatically via progressive disclosure on `name` + `description`.
- **Marketplace Submission Requirements**:
  - **Claude Code Official Marketplace (`anthropics/claude-plugins-official`)**: Requires manual submission via `claude.ai` with validated `plugin.json`, `marketplace.json`, `README.md`, `LICENSE`, privacy/data-handling disclosures, and human review. No automatic listing exists.
  - **GitHub / Community Catalogs (`skills.sh`, custom marketplaces)**: Distributed via public GitHub repository with `.claude-plugin/marketplace.json` and `SKILL.md`.
