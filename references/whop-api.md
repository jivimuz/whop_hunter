# Whop API v1 & Content Rewards Integration Reference

## 1. Platform Split (Verified December 2026)
- **Content Rewards (`https://contentrewards.com`)** hosts public clipping/UGC campaign discovery (`/c/discover`), campaign briefs (`/c/campaigns/<uuid>`), creator joining, asset packs, view verification, bot scoring, and creator earnings balances.
- **Whop (`https://whop.com` / `https://api.whop.com/api/v1`)** handles payment processing, `Whop Balance`, KYC verification, bank/PayPal/wallet payouts, memberships, and official REST APIs + webhooks.

## 2. Official Whop Developer API v1
| Setting | Sandbox (Default) | Production |
| --- | --- | --- |
| Base URL | `https://sandbox-api.whop.com/api/v1` | `https://api.whop.com/api/v1` |
| Developer Dashboard | `https://sandbox.whop.com/dashboard/developer` | `https://whop.com/dashboard/developer` |
| Environment Variable | `WHOP_ENVIRONMENT=sandbox` | `WHOP_ENVIRONMENT=production` |

### Authentication & Headers
- `Authorization: Bearer $WHOP_API_KEY` (never commit keys; never mix sandbox and production keys)
- `Api-Version-Date: 2026-08-14`
- `Idempotency-Key: <uuid>` on `POST` mutations
- Rate limit: `600 requests/minute` per operation per credential (`429` on excess). Whop Hunter defaults to `<= 300 req/min` with exponential backoff.

### Verified Endpoints Used
- `GET /accounts`, `GET /accounts/{id}` — Account identity & verification
- `GET /memberships` — Community membership verification
- `GET /payouts`, `GET /payouts/{id}`, `GET /payouts/methods` — Actual completed payouts tracking
- `GET /payments`, `GET /transfers` — Financial movement reconciliation
- `GET /webhooks`, `POST /webhooks` — Real-time payout and ledger event subscriptions

### Standard Webhooks v1 Verification
- Legacy v2/v5 webhooks stopped December 6, 2026.
- Signed payload: `{webhook-id}.{webhook-timestamp}.{raw_body}`
- Algorithm: `HMAC-SHA256` keyed with the **raw UTF-8 bytes** of the full `ws_...` secret (do NOT strip `ws_` and do NOT base64-decode the secret).
- Header format: `webhook-signature: v1,<base64_digest>`
- Replay window: reject if `|now - webhook-timestamp| > 300s`.
- Implementation: `verify_whop_webhook()` in `scripts/whop_hunter/integrations/whop_client.py`.

## 3. Default Zero-API-Key Mode: Chrome MCP Browser Session
When `whop.integration_mode: "chrome_mcp"` (the default), **no `WHOP_API_KEY` is required**:
- The host agent (Claude Code / Google Antigravity) uses its connected **Chrome MCP server** against the user's already signed-in Chrome browser on `https://contentrewards.com` and `https://whop.com`.
- Run `whop-hunter chrome-plan <action>` (`discover`, `inspect_campaign`, `join_campaign`, `submit_clip`, `sync_submissions`, `sync_balances`) to get deterministic extraction steps and safety gates.
- Save extracted DOM/JSON snapshots and run `whop-hunter ingest-snapshot --kind <campaigns|submissions|balances> --file <snapshot.json>` to persist them cleanly into SQLite.
- Never ask for passwords or cookies, never bypass 2FA/CAPTCHAs, and always require explicit user approval before first-time public posting, joining binding terms, or withdrawing funds.

## 4. Content Rewards Public Discovery (Fallback / Headless)
- Endpoint: `https://contentrewards.com/c/discover` (public Next.js App Router page containing live campaign catalog in RSC payloads).
- Never bypass login walls, CAPTCHAs, or locked asset packs (`Visible once you join`). When a campaign requires joining to unlock reference files, use Chrome MCP (with user approval) or pause and request the authorized footage path.
