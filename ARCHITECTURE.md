# Whop Hunter — System Architecture

## 1. Architectural Overview

**Whop Hunter** is a modular, persistent, marketplace-ready AI Agent Skill and Python automation runtime designed to discover, evaluate, execute, quality-check, submit, and monitor paid creator campaigns across **Content Rewards** and **Whop**.

```mermaid
flowchart TD
    User["User / Agent Host (Claude Code, Antigravity, CLI)"] --> CLI["Unified CLI & Slash Command Router (/whop-hunter)"]
    CLI --> Sched["Autonomous Scheduler & Worker Loop"]
    CLI --> Dash["Optional Local Web Dashboard (FastAPI)"]

    Sched --> Disc["Campaign Discovery Engine"]
    Disc --> CR["Content Rewards Public Adapter"]
    Disc --> WhopAPI["Whop API v1 Integration Layer"]
    Disc --> Feed["Authorized Local / Feed Importer"]

    Disc --> Store[("SQLite Persistent State Store")]
    Sched --> Analyzer["Campaign Analyzer & Scorer"]
    Analyzer --> AI["Adaptable AI Provider Layer (Claude / Gemini / OmniRoute / OpenAI)"]
    Analyzer --> Classifier["Task Classifier & Capability Router"]

    Classifier --> Clip["Video Clipping Engine (FFmpeg + Whisper/Speech + Scene/Audio Analysis + QC)"]
    Classifier --> Social["Social / Writing / Design / Research Task Executors"]

    Clip --> QC["Automated Quality Control Gate"]
    Social --> QC
    QC --> Policy["Safety & Approval Policy Guard"]
    Policy --> Sub["Submission Manager & Status Monitor"]
    Sub --> WhopAPI
    Sub --> Store

    WhopAPI --> Rev["Revenue & Profit Tracker (Estimated / Approved / Cleared / Paid Out)"]
    Sub --> Rev
    Rev --> Store
```

---

## 2. Design Principles

1. **Strict Separation of Platform Adapters**: Whop API v1 (`whop_client.py`) and Content Rewards (`content_rewards.py`) live in isolated integration adapters so upstream API or HTML changes never ripple into scoring, clipping, or accounting logic.
2. **Honest Evidence-Based Intelligence**: No fabricated competition numbers, fake endpoints, or mock revenue. Every estimated metric includes a `confidence` tag and `evidence` array.
3. **Checkpoint-Resumable State Machine**: Every campaign and job step persists atomically to SQLite (`~/.whop-hunter/whop_hunter.db` or configured `data_dir`). Killing and restarting the worker resumes unfinished tasks from the last committed checkpoint.
4. **Human-in-the-Loop Safety Boundaries**: Research, analysis, video editing, and package preparation can run autonomously. Irreversible actions (first-time public posting, accepting binding terms, spending money, security changes) are gated by an explicit `ApprovalPolicy` engine that records signed user approvals in SQLite.
5. **Graceful Tool Degradation**: Video production uses `FFmpeg`/`ffprobe` as the core deterministic engine, with pluggable adapters for speech transcription (`faster-whisper` / `openai-whisper` / external API / SRT import), face/speaker tracking (`opencv` Haar/DNN when installed, intelligent crop fallback otherwise), and scene detection (`pyscenedetect` or FFmpeg `scdet`).

---

## 3. Core Subsystems

### 3.1 Whop & Content Rewards Integration Layer (`scripts/whop_hunter/integrations/`)
- **`whop_client.py`**:
  - Official Whop API v1 client (`https://api.whop.com/api/v1` and `https://sandbox-api.whop.com/api/v1`).
  - Defaults to `sandbox` unless `WHOP_ENVIRONMENT=production`.
  - Enforces token-bucket rate limiting (configurable, default <= 550 req/min below Whop's 600 req/min ceiling), exponential backoff on `429`/`5xx`, `Idempotency-Key` support, and `Api-Version-Date` pinning.
  - Endpoints wrapped: `/accounts`, `/memberships`, `/payouts`, `/payouts/methods`, `/payments`, `/transfers`, `/webhooks`.
  - Includes **Standard Webhooks v1 HMAC-SHA256 signature verifier** (`verify_whop_webhook`) handling Whop's raw UTF-8 `ws_...` secret and 5-minute replay window.
- **`content_rewards.py`**:
  - Fetches and parses public campaign cards and detail pages from `https://contentrewards.com/c/discover` and `https://contentrewards.com/c/campaigns/<uuid>` with polite throttling, caching, and explicit `User-Agent`.
  - Extracts campaign title, URL, creator/agency, verified badge, payment model (`cpm`, `pool`, `per_post`, `retainer`), CPM rate, budget spent/total/remaining, participant/clip count, platforms, category, status, and brief text.
  - Supports importing structured campaign JSON/YAML files (for private Whop communities or offline testing) and generating Playwright-assisted browser action plans when authenticated web actions are needed.

### 3.2 Persistent Storage & State Machine (`scripts/whop_hunter/storage.py`)
SQLite database in WAL mode with foreign keys enabled:
- `campaigns` — Normalized campaign records, deduplicated by `canonical_url` / `external_id`, including raw extracted fields, task classification, eligibility flags, and computed score breakdown.
- `tasks` — Persistent work queue with state machine: `queued -> analyzing -> producing -> qc_pending -> qc_failed -> ready_for_approval -> approved -> submitting -> submitted -> monitoring -> completed | rejected | paused | failed`, plus `checkpoint_json`, `retry_count`, `next_retry_at`, and `worker_id`.
- `deliverables` — Generated clips, thumbnails, captions, research briefs, QC reports, and SHA-256 content hashes (for duplicate prevention).
- `submissions` — External post URLs, submission IDs, platform, posted timestamp, 30-minute submission SLA tracking, review status (`pending_review`, `approved`, `rejected`, `flagged`, `overdue`), rejection reasons, and view snapshots.
- `revenue_ledger` — Strict double-checked accounting separating `estimated`, `pending_approval`, `approved`, `cleared_cr`, `paid_out`, plus `operating_costs` (AI tokens, compute, storage) and `production_seconds`.
- `approvals` — Audit log of explicit user approvals for publishing policies, individual posts, or binding actions.
- `worker_state` & `activity_log` — Singleton worker control state (`running`, `paused`, `stopped`, `emergency_stop`), heartbeat, and structured audit trail.

### 3.3 Campaign Scoring & Task Classification (`scripts/campaign_analyzer.py`)
- **Hard Exclusion Filters**: Automatically filters out expired/closed campaigns, depleted budgets (`budget_remaining <= 0`), duplicates, unclear/missing payment terms, negative expected return, or prohibited content.
- **Weighted Opportunity Score (0–100)**:
  - `Revenue Potential` (**25%**): Effective net CPM after Content Rewards fee (10% / 7% / 0%), remaining budget runway, max payout cap, flat bonus.
  - `Acceptance Probability` (**25%**): Evidence-backed score based on brief clarity, creator verification status, reasonable `min_payout` threshold, explicit format specs, and user's historical approval rate (explicitly labeled as `estimated` with evidence list).
  - `Competition Level` (**20%**): Derived from observable `budget_remaining / max(participants, 1)` and budget utilization percentage (labeled `unavailable` / neutral if participant count is missing — never fabricated).
  - `Production Difficulty` (**15%**): Availability of source materials, required edit complexity, turnaround constraints.
  - `Time Efficiency` (**15%**): Expected production minutes vs. expected value and repeatability.
- **Task Classifier**: Routes each campaign to `video_clipping`, `social_media_post`, `graphic_design`, `copywriting`, `research`, or `unsupported` (honestly flagging campaigns requiring unavailable tools such as live on-camera filming unless UGC assets exist).

### 3.4 Adaptable AI Provider Layer (`scripts/whop_hunter/ai_provider.py`)
Unified provider interface supporting:
- **Anthropic Claude** (`ANTHROPIC_API_KEY`, Messages API)
- **Google Gemini** (`GEMINI_API_KEY`, Generative Language API)
- **OmniRoute** (`OMNIROUTE_API_KEY`, configurable base URL)
- **OpenAI-Compatible APIs** (`OPENAI_API_KEY`, configurable base URL — covers OpenAI, OpenRouter, Ollama, vLLM, Groq, etc.)

**Complexity-Aware Model Routing**:
- `fast` tier — Campaign brief parsing, eligibility extraction, classification.
- `reasoning` tier — Transcript highlight detection, hook scoring, rejection root-cause analysis.
- `creative` tier — Captions, hooks, titles, promotional copy, thumbnail text.
- `reviewer` tier — Independent QC compliance review against campaign brief rules.

**Zero-Key Fallback**: Deterministic rule-based heuristics allow discovery, scoring, transcript energy/pause-based clipping, and tests to run reliably even when no LLM API key is configured.

### 3.5 Video Clipping Engine & QC Gate (`scripts/video_clipper.py`)
Four-stage modular media pipeline:
1. **Source Ingestion & Analysis**:
   - Inspects media via `ffprobe` (resolution, FPS, audio channels, bitrate, duration).
   - Supports local authorized files and `yt-dlp` downloads for explicitly campaign-authorized URLs.
   - Extracts 16kHz mono WAV audio via FFmpeg.
   - Runs pluggable speech transcription adapter (`faster-whisper`, `openai-whisper`, API Whisper, or existing `.srt`/`.vtt`/JSON transcript) to produce word/segment timestamps — **never invents dialogue or timestamps**.
   - Detects silence intervals (`silencedetect`), audio energy peaks (`astats`/RMS), and scene cuts (`scdet` / `PySceneDetect`).
2. **Clip Selection**:
   - Combines transcript segments with audio energy and LLM reasoning (when configured) to rank viral-worthy segments (default 15–58s, respecting campaign min/max duration).
   - Outputs structured `ClipCandidate` records: `start_sec`, `end_sec`, `duration_sec`, `topic`, `hook`, `viral_assessment`, `selection_reason`, `transcript_excerpt`.
3. **Professional 9:16 Vertical Editing (FFmpeg)**:
   - Intelligent vertical reframing to `1080x1920` (9:16) with speaker/face-center tracking via OpenCV when available, or smart center-weighted crop with subtle safe framing.
   - Dynamic word/phrase-synchronized ASS subtitles (`SubStation Alpha`) positioned in the social safe zone (avoiding TikTok/Reels right-rail icons and bottom caption overlay), highlighting key power words in bold accent color.
   - Optional silence trimming for tighter pacing.
   - Broadcast-standard audio loudness normalization (`loudnorm=I=-14:TP=-1.5:LRA=11` for social platforms).
   - Subtle, tasteful color balance (`eq` contrast/saturation tuning — never garish or artificial).
   - Thumbnail frame extraction (`1080x1920` or `1280x720` JPEG/PNG) from peak-hook frame.
4. **Automated Quality Control Gate**:
   - Verifies file integrity (`ffprobe` container/stream decode check).
   - Verifies exact resolution (e.g., `1080x1920`), aspect ratio (`9:16`), FPS (>= 24), duration within campaign bounds.
   - Verifies audio stream presence and integrated loudness/silence ratio (rejects silent/clipped exports).
   - Verifies subtitle presence, timestamp monotonicity, and alignment within clip bounds.
   - Checks campaign brief compliance (no banned keywords, duration bounds, required metadata).
   - Rejects failing clips with structured defect codes and supports automated retry with adjusted parameters.

### 3.6 Modular Non-Video Task Executors (`scripts/whop_hunter/task_executors.py`)
- **Social Media Content**: Platform-tailored post packages (TikTok, Reels, Shorts, X, LinkedIn) with hooks, captions, hashtag sets, and posting checklists.
- **Graphic Design**: Programmatic Pillow (`PIL`) generator for clean thumbnails, banners, and promo cards with typography, safe margins, and brand color palettes.
- **Writing**: Structured captions, descriptions, product copy, and campaign articles (AI-assisted or template-driven).
- **Research**: Structured product/competitor/audience research briefs saved as Markdown + JSON submission packages.
- **Honest Capability Guard**: Clearly marks tasks requiring physical filming, paid ads, or unsupported proprietary software as `manual_required` / `unsupported`.

### 3.7 Submission Manager, Safety Policy & Revenue Tracker
- **`submission_manager.py`**:
  - Validates deliverables against QC and campaign rules before submission.
  - Enforces the **Approval Policy Guard** (blocks first-time public posting, spending, or binding actions without recorded approval; supports user-configured autonomous allowlist rules once explicitly approved).
  - Enforces duplicate prevention (SHA-256 hash check per campaign) and Content Rewards' **30-minute post-to-submit SLA** warning/check.
  - Records submission IDs, external post URLs, timestamps, approval statuses, and rejection reasons; feeds rejection insights into a persistent `lessons_learned` table to improve future QC checks.
- **`revenue_tracker.py`**:
  - Tracks full funnel metrics (discovered, selected, joined, completed, pending, approved, rejected).
  - Strictly separates `estimated`, `pending`, `approved`, `cleared_cr`, and `paid_out`.
  - Calculates `Net Profit = Actual Completed Payouts - Actual Operating Costs` and `Effective Hourly Earnings = Net Profit / (Production Hours)`.
  - Generates Daily, Weekly, and Monthly Markdown/JSON reports.

### 3.8 Autonomous Scheduler & Optional Dashboard
- **`scheduler.py`**:
  - Supports `continuous`, `scheduled`, and `manual` modes.
  - Implements bounded concurrency (`max_concurrent_jobs`), configurable discovery/execution intervals, exponential backoff retries, graceful SIGTERM/SIGINT checkpointing, `pause`, `resume`, and `emergency_stop`.
  - Resumes incomplete tasks automatically after crash or restart.
- **`dashboard/app.py`** (Optional FastAPI + lightweight self-contained HTML UI):
  - Displays worker status, current campaign, task queue, campaign rankings, earnings breakdown (Estimated vs. Approved vs. Paid Out), recent activity, and error logs, plus Pause/Resume/Stop controls. Core CLI/agent works completely without it.
