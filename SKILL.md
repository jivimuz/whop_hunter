---
name: whop-hunter
description: Autonomous Whop and Content Rewards campaign execution agent. Use this skill when the user asks to discover, evaluate, score, clip videos for, execute, submit, monitor, or track earnings from paid Whop or Content Rewards clipping, UGC, social media, design, writing, or research campaigns, or invokes /whop-hunter with any subcommand.
---
# Whop Hunter — Autonomous Campaign Execution Agent

Whop Hunter discovers legitimate paid campaigns across **Content Rewards** (`contentrewards.com`) and **Whop** (`whop.com`), evaluates profitability and eligibility with transparent evidence, produces short-form 9:16 video clips and modular campaign deliverables, enforces automated quality control and safety approval gates, tracks submission statuses, and accounts for actual vs. estimated revenue in a persistent resumable loop.

## Prerequisites & Setup

Before first execution, verify the local environment and initialize config/database:

```bash
python3 scripts/setup.py --init-config
```

Required tools: Python 3.10+, `ffmpeg` + `ffprobe`, and Python dependencies (`pip install pyyaml httpx beautifulsoup4 jsonschema pillow`). Optional enhancements: `faster-whisper` or `openai-whisper` (speech-to-text), `opencv-python` (speaker face tracking), `yt-dlp` (authorized source download), `fastapi` + `uvicorn` (optional local dashboard).

## Command Routing (`/whop-hunter`)

Map user invocations directly to [whop_hunter_cli.py](./scripts/whop_hunter_cli.py):

| Slash Command | CLI Invocation | Purpose |
| --- | --- | --- |
| `/whop-hunter` | `python3 scripts/whop_hunter_cli.py run --mode continuous --max-cycles 0` | Start continuous autonomous campaign worker |
| `/whop-hunter discover` | `python3 scripts/whop_hunter_cli.py discover` | Discover live public campaigns & local feeds |
| `/whop-hunter analyze` | `python3 scripts/whop_hunter_cli.py analyze --top 15` | Score, filter, classify, and rank campaigns |
| `/whop-hunter execute` | `python3 scripts/whop_hunter_cli.py execute [--campaign-id ID] [--source VIDEO]` | Execute or resume selected campaign task |
| `/whop-hunter clip` | `python3 scripts/whop_hunter_cli.py clip --source VIDEO --out DIR [--transcript SRT]` | Run 4-stage FFmpeg 9:16 video clipping & QC |
| `/whop-hunter submit` | `python3 scripts/whop_hunter_cli.py submit --submission-id ID --post-url URL` | Validate policy/SLA and record submission |
| `/whop-hunter monitor` | `python3 scripts/whop_hunter_cli.py monitor` | Check submission statuses & rejection lessons |
| `/whop-hunter earnings` | `python3 scripts/whop_hunter_cli.py earnings [--sync-whop]` | Show staged earnings, costs, and net profit |
| `/whop-hunter status` | `python3 scripts/whop_hunter_cli.py status` | Show worker state and queue counts |
| `/whop-hunter pause` | `python3 scripts/whop_hunter_cli.py pause` | Pause autonomous worker cleanly |
| `/whop-hunter resume` | `python3 scripts/whop_hunter_cli.py resume` | Resume paused worker from last checkpoint |
| `/whop-hunter stop` | `python3 scripts/whop_hunter_cli.py stop [--emergency]` | Safely stop active workers |
| `/whop-hunter report` | `python3 scripts/whop_hunter_cli.py report --period daily` | Generate daily/weekly/monthly Markdown report |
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
   - Autonomously discovering, analyzing, downloading authorized footage, editing clips, running QC, and preparing submission packages is permitted.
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