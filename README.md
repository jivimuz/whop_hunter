# Whop Hunter — Autonomous Campaign Execution Agent Skill

[![Agent Skills Spec](https://img.shields.io/badge/Agent_Skills-Open_Standard-blue)]()
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-green)]()
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](./LICENSE)

**Whop Hunter** is a production-ready, marketplace-installable AI Agent Skill and persistent Python automation worker that discovers, evaluates, executes, quality-checks, submits, monitors, and accounts for paid creator campaigns across **Content Rewards** (`contentrewards.com`) and **Whop** (`whop.com`).

> **Architecture Reality Note (December 2026):** Content Rewards (formerly "Whop Content Rewards") operates its campaign marketplace at `contentrewards.com` while **Whop** (`api.whop.com/api/v1`) handles payment processing, `Whop Balance`, KYC, and bank/wallet payouts. Whop Hunter integrates **both**: live public campaign discovery from `contentrewards.com/c/discover` and official Whop API v1 + Standard Webhooks v1 for payout reconciliation. See [WHOP_RESEARCH.md](./WHOP_RESEARCH.md).

---

## Key Capabilities

- **Autonomous Campaign Discovery (`scripts/campaign_discovery.py`)**: Parses live public campaigns from `contentrewards.com/c/discover`, supports local JSON/YAML feeds, deduplicates in SQLite WAL, and validates records against `resources/campaign-schema.json`.
- **Evidence-Based Scoring & Task Routing (`scripts/campaign_analyzer.py`)**: Scores campaigns across Revenue Potential (25%), Acceptance Probability (25%), Competition Level (20%), Production Difficulty (15%), and Time Efficiency (15%) with explicit `evidence` and `confidence` tags—never fabricating competition or approval figures.
- **4-Stage Short-Form Video Clipping Engine (`scripts/video_clipper.py`)**: FFmpeg + `ffprobe` pipeline supporting audio/silence/scene analysis, pluggable speech transcription (`faster-whisper`, `openai-whisper`, `.srt`/`.vtt`/`.json`), 9:16 vertical smart reframing (OpenCV speaker face-centering when installed), dynamic synchronized ASS subtitles with keyword highlighting, `-14 LUFS` audio normalization, thumbnail extraction, and an automated **Quality Control Gate** with auto-regeneration.
- **Modular Non-Video Task Executors (`scripts/whop_hunter/task_executors.py`)**: Handles Social Media Content, Graphic Design (Pillow PNG thumbnails/banners), Copywriting, Research briefs, and honestly flags unsupported campaigns.
- **Safety & Approval Policy Guard (`scripts/whop_hunter/safety.py`)**: Enforces explicit user approval before first-time public posting, accepting binding terms, spending money, security changes, or irreversible actions.
- **Strict-Stage Revenue & Profit Accounting (`scripts/revenue_tracker.py`)**: Separates `estimated`, `pending_review`, `approved`, `cleared_cr`, and `paid_out` (synced via Whop API v1 `GET /payouts`). Calculates `Net Profit = Actual Completed Payouts - Actual Operating Costs` and effective hourly earnings.
- **Resumable Continuous Autonomous Worker (`scripts/scheduler.py`)**: Supports `continuous`, `scheduled`, and `manual` modes with SQLite checkpoints, retries, rate limits, `pause`/`resume`/`stop`/`emergency-stop`, and crash recovery.
- **Multi-Provider AI Layer (`scripts/whop_hunter/ai_provider.py`)**: Anthropic Claude, Google Gemini, OmniRoute, OpenAI-compatible endpoints, plus deterministic zero-key heuristic fallback.
- **Optional Local Dashboard (`dashboard/app.py`)**: Lightweight FastAPI UI for live monitoring and worker control (core CLI works independently without it).

---

## Installation

### 1. Dependencies

```bash
# System media tooling (Ubuntu/Debian)
sudo apt-get update && sudo apt-get install -y ffmpeg

# Required Python packages
pip install -e .
# Or install directly:
pip install pyyaml httpx beautifulsoup4 jsonschema pillow

# Optional enhancements (speech transcription, speaker tracking, yt-dlp, dashboard)
pip install faster-whisper opencv-python yt-dlp fastapi uvicorn
```

### 2. Claude Code Installation

#### Project-Level Installation (shared with repo team)
```bash
mkdir -p .claude/skills
git clone https://github.com/<your-org>/whop-hunter.git .claude/skills/whop-hunter
```

#### User-Level Installation (available across all projects)
```bash
mkdir -p ~/.claude/skills
git clone https://github.com/<your-org>/whop-hunter.git ~/.claude/skills/whop-hunter
```

#### Plugin / Self-Hosted Marketplace Installation
```bash
# Register repository as a Claude Code plugin marketplace
claude plugin marketplace add https://github.com/<your-org>/whop-hunter
claude plugin install whop-hunter@whop-hunter-marketplace
```

**Discovery & Usage in Claude Code:**  
Claude Code automatically discovers `.claude/skills/whop-hunter/SKILL.md` (and `~/.claude/skills/whop-hunter/SKILL.md`) via its YAML frontmatter. Trigger it naturally by asking about Whop clipping/campaigns, or invoke it directly via slash commands:
- `/whop-hunter`
- `/whop-hunter discover`
- `/whop-hunter analyze`
- `/whop-hunter clip --source ./podcast.mp4 --out ./clips`

---

### 3. Google Antigravity Installation

#### Workspace Installation (project-specific)
```bash
mkdir -p .agents/skills
git clone https://github.com/<your-org>/whop-hunter.git .agents/skills/whop-hunter
```

#### Global Installation (all workspaces on machine)
```bash
mkdir -p ~/.gemini/config/skills
git clone https://github.com/<your-org>/whop-hunter.git ~/.gemini/config/skills/whop-hunter
```

**Discovery & Usage in Google Antigravity:**  
Antigravity walks upward from your workspace root for `.agents/skills/*/SKILL.md` and loads global skills from `~/.gemini/config/skills/*/SKILL.md` using progressive disclosure (`name` + `description`). Ask Antigravity to find or execute Whop campaigns or type `/whop-hunter <subcommand>`.

---

### 4. Configuration (Chrome MCP Zero-API-Key Default)

Initialize your local configuration:

```bash
python3 scripts/setup.py --init-config
```

**Default Mode — Chrome MCP (No API Key Required):**  
If you are already signed into `contentrewards.com` and `whop.com` in Chrome with a Chrome MCP server connected to Claude Code or Antigravity, **no `WHOP_API_KEY` is needed** (`whop.integration_mode: "chrome_mcp"` is enabled by default). The agent reads campaigns, briefs, submission statuses, and balances directly through Chrome MCP and persists them via:

```bash
whop-hunter chrome-plan discover
whop-hunter ingest-snapshot --kind campaigns --file ./snapshot.json
whop-hunter chrome-plan sync_balances
whop-hunter ingest-snapshot --kind balances --file ./balances.json
```

**Optional API / LLM Credentials (only if you want API payout sync or LLM scoring/captions):**

```bash
# Optional: Official Whop Developer API v1 (only if switching integration_mode to "api" or "hybrid")
export WHOP_ENVIRONMENT="sandbox"          # set "production" only for live payout sync
export WHOP_API_KEY="your_whop_api_key"
export WHOP_WEBHOOK_SECRET="ws_..."

# Optional AI Provider (runs in zero-key deterministic heuristic mode if unset)
export ANTHROPIC_API_KEY="sk-ant-..."
# or export GEMINI_API_KEY="..."
# or export OMNIROUTE_API_KEY="..." && export OMNIROUTE_BASE_URL="http://localhost:20128/v1"
# or export OPENAI_API_KEY="sk-..."
```

---

## One-Command Quick Start (Auto-Bootstrap & Continuous Loop)

Run **one command** to automatically initialize config/DB, launch the live dashboard, and loop continuously discovering, scoring, executing, and monitoring campaigns:

```bash
# Foreground continuous autonomous loop (Ctrl+C to stop cleanly)
whop-hunter
# or without installing:
python3 scripts/whop_hunter_cli.py

# Detached background daemon (+ live web dashboard at http://127.0.0.1:8787)
whop-hunter --background

# Monitor or control the running loop anytime
whop-hunter status
whop-hunter logs -n 80
whop-hunter pause
whop-hunter resume
whop-hunter stop
```

> **Automatic Video Source Watching:** Drop authorized footage into `~/.whop-hunter/sources/` named with the campaign ID, external ID, or slug (e.g. `campaign_1.mp4`) and the running loop automatically unblocks paused clipping tasks, generates 9:16 QC-verified shorts, and prepares submission packages on the next cycle.

---

## Individual Commands & Advanced Workflows

```bash
# Single-cycle test run (no infinite loop)
python3 scripts/whop_hunter_cli.py --once

# Custom loop cadence or watched source directory
python3 scripts/whop_hunter_cli.py --background --interval 30 --discover-interval 900 --source-dir ~/footage

# Diagnostics / manual step-by-step subcommands
python3 scripts/whop_hunter_cli.py setup
python3 scripts/whop_hunter_cli.py discover --limit 30
python3 scripts/whop_hunter_cli.py analyze --top 10
python3 scripts/whop_hunter_cli.py clip --source ./authorized_podcast.mp4 --transcript ./authorized_podcast.srt --out ./out_clips
python3 scripts/whop_hunter_cli.py execute --campaign-id 1 --source ./authorized_podcast.mp4
python3 scripts/whop_hunter_cli.py approve --action first_public_post --target submission:1
python3 scripts/whop_hunter_cli.py submit --submission-id 1 --post-url https://www.tiktok.com/@you/video/123
python3 scripts/whop_hunter_cli.py monitor
python3 scripts/whop_hunter_cli.py earnings --sync-whop
python3 scripts/whop_hunter_cli.py report --period daily
python3 scripts/whop_hunter_cli.py dashboard --port 8787
```

---

## Marketplace Distribution & Submission Requirements

Whop Hunter includes valid manifests for portable distribution (`.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `SKILL.md`, `LICENSE`, `CHANGELOG.md`). **Listing on third-party marketplaces is NOT automatic:**

1. **Anthropic Official Claude Code Plugin Marketplace (`anthropics/claude-plugins-official`)**:
   - Requires manual bundle submission via `claude.ai` (source validation, listing metadata, privacy/data-handling disclosures, compliance review, and Anthropic human approval).
   - Validate locally first with `claude plugin validate .`.
2. **Self-Hosted GitHub Marketplace**:
   - Push this repository to a public GitHub repo; users register it directly via `claude plugin marketplace add <repo-url>`.
3. **Open Agent Skills Registries (`skills.sh` / community catalogs)**:
   - Follow each registry's PR/CLI submission guidelines pointing to this repo's `SKILL.md`.

---

## Honest Technical Limitations

- **No Official Campaign Discovery/Submission REST API**: Whop API v1 covers accounts, memberships, payouts, transfers, and webhooks—not Content Rewards campaign browsing or submission. Public discovery uses `contentrewards.com/c/discover`, while joining campaigns, downloading locked footage packs, and submitting posted URLs require an authenticated user session (never bypassed automatically).
- **Transcription Accuracy**: Local Whisper (`faster-whisper`/`openai-whisper`) is optional due to model download size. Without Whisper or a supplied `.srt`/`.vtt`/`.json` transcript, Whop Hunter selects clips using real audio energy/silence/scene boundaries and **never fabricates dialogue**.
- **Social Publishing Quotas**: Automatic posting to TikTok/Reels/Shorts/X requires official per-platform OAuth credentials and explicit user opt-in in `safety.autonomous_publishing`.

---

## Running Tests

```bash
pytest -v tests/
```
