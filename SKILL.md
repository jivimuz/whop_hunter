---
name: whop-hunter
description: One-command autonomous Whop and Content Rewards campaign execution plugin. Running /whop-hunter automatically bootstraps everything and loops continuously discovering, scoring, executing, clipping, QC-checking, preparing submissions, monitoring, and tracking earnings from paid Whop or Content Rewards campaigns.
---
# Whop Hunter — One-Command Continuous Autonomous Campaign Agent

Whop Hunter discovers legitimate paid campaigns across **Content Rewards** (`contentrewards.com`) and **Whop** (`whop.com`), evaluates profitability and eligibility with transparent evidence, produces short-form 9:16 video clips and modular campaign deliverables, enforces automated quality control and safety approval gates, tracks submission statuses, and accounts for actual vs. estimated revenue in a persistent, self-recovering continuous loop.

## One-Command Autonomous Launch (`/whop-hunter`)

When the user invokes **`/whop-hunter`** (or asks to start hunting/running campaigns without a specific subcommand), execute the **Zero-Setup One-Command Continuous Loop** immediately—do **NOT** ask the user to run `setup`, `discover`, `analyze`, or `execute` one by one:

1. **Launch Everything in One Command**:
   ```bash
   python3 scripts/whop_hunter_cli.py --background
   ```
   This single command automatically:
   - Bootstraps `~/.whop-hunter/config.yaml`, SQLite WAL database, workspaces, and watched source folder (`~/.whop-hunter/sources`) on first run.
   - Starts the resilient **continuous autonomous loop** (`mode=continuous`, unbounded `max_cycles=0`) that repeats non-stop:
     `DISCOVER -> ANALYZE & SCORE -> AUTO-UNBLOCK SOURCES -> EXECUTE ELIGIBLE CAMPAIGNS -> QC -> PREPARE SUBMISSIONS -> MONITOR -> TRACK REVENUE -> SLEEP -> REPEAT`
   - Auto-starts the optional local live dashboard (`http://127.0.0.1:8787`) when `fastapi` + `uvicorn` are installed.
   - Recovers automatically from transient network/API errors and saves checkpoints to SQLite across restarts.
   - *(Foreground alternative in terminal: `whop-hunter` or `python3 scripts/whop_hunter_cli.py`)*

2. **Automatic Chrome MCP Loop Augmentation (Zero API Key)**:
   - If a **Chrome MCP server** is connected to the user's already logged-in Chrome browser, immediately perform an initial logged-in sync of `https://contentrewards.com/c/discover`, submissions, and balances via Chrome MCP and persist them with `python3 scripts/whop_hunter_cli.py ingest-snapshot --kind <campaigns|submissions|balances> --file <json>` so the background loop immediately scores and executes them too.
   - Whenever the user drops authorized source footage into `~/.whop-hunter/sources/` (named with the campaign ID, external ID, or slug), the running loop automatically detects it, unblocks paused `video_clipping` tasks, clips 9:16 shorts with QC, and prepares submission packages on the next cycle.

3. **Report Status & Keep Running**:
   - After launching, check `python3 scripts/whop_hunter_cli.py status` and summarize for the user: worker PID, live dashboard URL, log path (`~/.whop-hunter/whop_hunter.log`), active/eligible campaigns, any tasks `ready_for_approval`, and how to stop (`/whop-hunter stop`) or pause (`/whop-hunter pause`).

## Command Routing (`/whop-hunter`)

Map user invocations directly to [whop_hunter_cli.py](./scripts/whop_hunter_cli.py):

| Slash Command | CLI Invocation | Purpose |
| --- | --- | --- |
| `/whop-hunter` | `python3 scripts/whop_hunter_cli.py --background` | **1-command start**: auto-bootstrap + continuous autonomous loop (+ dashboard) |
| `/whop-hunter start` | `python3 scripts/whop_hunter_cli.py start` | Foreground continuous autonomous loop (default `max-cycles=0`) |
| `/whop-hunter status` | `python3 scripts/whop_hunter_cli.py status` | Show live daemon PID, worker state, queue counts & summary |
| `/whop-hunter logs` | `python3 scripts/whop_hunter_cli.py logs -n 80` | View recent output from the continuous worker loop |
| `/whop-hunter pause` | `python3 scripts/whop_hunter_cli.py pause` | Pause continuous loop cleanly after current checkpoint |
| `/whop-hunter resume` | `python3 scripts/whop_hunter_cli.py resume` | Resume paused continuous loop |
| `/whop-hunter stop` | `python3 scripts/whop_hunter_cli.py stop [--emergency]` | Stop continuous worker and background daemon cleanly |
| `/whop-hunter discover` | `python3 scripts/whop_hunter_cli.py discover` | Manual one-off discovery sweep |
| `/whop-hunter analyze` | `python3 scripts/whop_hunter_cli.py analyze --top 15` | Score, filter, classify, and rank campaigns |
| `/whop-hunter execute` | `python3 scripts/whop_hunter_cli.py execute [--campaign-id ID] [--source VIDEO]` | Execute or resume a specific campaign task |
| `/whop-hunter clip` | `python3 scripts/whop_hunter_cli.py clip --source VIDEO --out DIR [--transcript SRT]` | Run 4-stage FFmpeg 9:16 video clipping & QC |
| `/whop-hunter submit` | `python3 scripts/whop_hunter_cli.py submit --submission-id ID --post-url URL` | Validate policy/SLA and record submission |
| `/whop-hunter monitor` | `python3 scripts/whop_hunter_cli.py monitor` | Check submission statuses & rejection lessons |
| `/whop-hunter earnings` | `python3 scripts/whop_hunter_cli.py earnings [--sync-whop]` | Show staged earnings, costs, and net profit |
| `/whop-hunter report` | `python3 scripts/whop_hunter_cli.py report --period daily` | Generate daily/weekly/monthly Markdown report |
| `/whop-hunter setup` | `python3 scripts/whop_hunter_cli.py setup` | Optional environment diagnostics check |
| Chrome MCP plan | `python3 scripts/whop_hunter_cli.py chrome-plan <action>` | Emit Chrome MCP steps (`discover`, `inspect_campaign`, `join_campaign`, `submit_clip`, `sync_submissions`, `sync_balances`) |
| Ingest Chrome data | `python3 scripts/whop_hunter_cli.py ingest-snapshot --kind <kind> --file <json>` | Persist campaigns, submissions, or balances read via Chrome MCP into SQLite |

## Default Mode: Chrome MCP Browser Session (Zero API Key)

By default (`whop.integration_mode: "chrome_mcp"`), Whop Hunter **does NOT require `WHOP_API_KEY`**:
1. When the host agent has a **Chrome MCP server** connected to the user's already logged-in Chrome browser, interact directly with `https://contentrewards.com` and `https://whop.com` through Chrome MCP tools (discover campaigns, read full briefs, join campaigns with approval, download unlocked asset packs, submit clip URLs, monitor submission statuses, and read Whop/Content Rewards balances).
2. Persist all data extracted from Chrome MCP into Whop Hunter's SQLite database via `whop-hunter ingest-snapshot --kind <campaigns|submissions|balances> --file <snapshot.json>`.
3. Never ask the user for raw passwords, cookies, or `WHOP_API_KEY` when Chrome MCP is available. Only use Whop Developer API v1 (`WHOP_API_KEY`) if the user explicitly switches `whop.integration_mode` to `api` or `hybrid`.

## Mandatory Operating Rules

1. **Read Campaign Briefs Individually**: Never assume every campaign shares identical rules, platforms, or duration limits.
2. **Honest Evidence & Accounting**:
   - Never fabricate competition data, approval probabilities, dialogue, or timestamps.
   - Never classify `estimated` or `approved` rewards as received income. Only `paid_out` payouts count toward `Actual Net Profit = Actual Completed Payouts - Actual Operating Costs`.
3. **Human Approval Gate (Hard Stop)**:
   - Autonomously looping to discover, analyze, download authorized footage, edit clips, produce deliverables, run QC, and prepare submission packages runs continuously without interrupting the user.
   - **STOP and request explicit user approval** before:
     - Publishing content publicly for the first time (`first_public_post`)
     - Accepting binding terms or purchases (`binding_terms`)
     - Spending money (`spend_money`)
     - Changing account security settings (`security_change`)
     - Performing irreversible account actions (`irreversible_action`)
   - Record explicit approval with: `python3 scripts/whop_hunter_cli.py approve --action <type> --target <ref>`.
4. **Compliance & Platform Boundaries**:
   - In Chrome MCP mode, operate strictly on authorized origins (`contentrewards.com`, `whop.com`) and stop immediately if a login wall, 2FA, or CAPTCHA appears.
   - If API mode is enabled, default to `sandbox` (`WHOP_ENVIRONMENT=production` only for live payouts).
   - Submit posted clip URLs within Content Rewards' **30-minute submission window** using linked accounts only. Never use fake views, bots, or duplicate spam submissions.

## Progressive Reference Guides

Load detailed documentation only when needed for the active phase:

- **Whop API v1 & Content Rewards Integration**: [whop-api.md](./references/whop-api.md)
- **Scoring Weights, Exclusions & Task Classifier**: [campaign-analysis.md](./references/campaign-analysis.md)
- **4-Stage Video Clipping Pipeline**: [clipping-workflow.md](./references/clipping-workflow.md)
- **Publishing, 30-Min SLA & Rejection Learning**: [submission-workflow.md](./references/submission-workflow.md)
- **Automated Quality Control Standards**: [quality-control.md](./references/quality-control.md)
- **Safety, Credentials & Approval Policy**: [safety-policy.md](./references/safety-policy.md)