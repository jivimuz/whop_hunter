# Whop Hunter — Implementation Plan

## Phase 1: Research & Architecture (Complete)
- [x] Investigate Whop Developer API v1 (endpoints, sandbox vs. production, auth scoping, 600 req/min rate limits, Standard Webhooks v1 `ws_` HMAC-SHA256 verification).
- [x] Investigate Content Rewards (`contentrewards.com` & Whop App) campaign models (CPM, Pool, Per-Post, Retainer), fee math (10%/7%/0%), 30-minute submission window, minimum payout thresholds, and rejection/anti-fraud rules.
- [x] Investigate Claude Code & Google Antigravity Agent Skills specifications and marketplace packaging requirements.
- [x] Author `WHOP_RESEARCH.md`, `ARCHITECTURE.md`, and `IMPLEMENTATION_PLAN.md`.

## Phase 2: Core Skill Package, Config, Storage & AI Layer
- [ ] Create complete portable directory layout under `whop-hunter/` including `SKILL.md`, `README.md`, `LICENSE`, `references/`, `scripts/`, `resources/`, `tests/`, `.claude-plugin/`.
- [ ] Implement `resources/config.example.yaml` and `resources/campaign-schema.json`.
- [ ] Implement `scripts/whop_hunter/config.py` (YAML + env var loading, encrypted/protected secret handling, zero hardcoded keys).
- [ ] Implement `scripts/whop_hunter/storage.py` (SQLite WAL schema, campaign/task/deliverable/submission/revenue/approval/worker tables, checkpoint persistence).
- [ ] Implement `scripts/whop_hunter/ai_provider.py` (Anthropic Claude, Google Gemini, OmniRoute, OpenAI-compatible HTTP adapters + complexity-based model router + deterministic fallback).
- [ ] Implement `scripts/whop_hunter/integrations/whop_client.py` (official Whop API v1 client + rate limiter + webhook HMAC-SHA256 verifier) and `scripts/whop_hunter/integrations/content_rewards.py` (public Discover HTML/JSON parser + campaign detail extractor + local feed importer).
- [ ] Implement `scripts/campaign_discovery.py` and `scripts/campaign_analyzer.py` (scoring engine with explicit evidence labels, hard exclusions, and task classifier).

## Phase 3: Video Production & Modular Task Execution
- [ ] Verify FFmpeg/ffprobe availability in environment and implement `scripts/video_clipper.py` with modular adapters:
  - Media probing (`ffprobe`) and authorized source download (`yt-dlp` adapter).
  - Audio extraction + silence/energy/scene detection.
  - Pluggable transcription adapter (`faster-whisper` / `openai-whisper` / Whisper API / SRT/VTT/JSON transcript loader).
  - Highlight candidate selector (transcript + energy + AI reasoning).
  - 9:16 vertical renderer (smart crop / OpenCV face-centered tracking, dynamic synchronized ASS subtitles with keyword highlighting, `loudnorm` audio normalization, tasteful color polish, thumbnail extraction).
  - Automated Quality Control gate with defect reporting and auto-regeneration support.
- [ ] Implement `scripts/whop_hunter/task_executors.py` for Social Media Content, Graphic Design (Pillow thumbnails/banners), Writing, Research, and honest unsupported-task detection.

## Phase 4: Submission, Safety Policy & Revenue Tracking
- [ ] Implement `scripts/whop_hunter/safety.py` (Approval Policy Guard blocking unauthorized first-time public posting, spending, binding terms, or account security changes; audit log).
- [ ] Implement `scripts/submission_manager.py` (deliverable validation, metadata generation, duplicate SHA-256 guard, 30-min SLA check, submission recording, status monitoring, rejection root-cause analysis).
- [ ] Implement `scripts/revenue_tracker.py` (strict Estimated vs. Pending vs. Approved vs. Cleared vs. Paid Out tracking, Net Profit = Actual Revenue - Actual Operating Costs, Effective Hourly Rate, Daily/Weekly/Monthly reports).

## Phase 5: Continuous Autonomous Worker, CLI & Optional Dashboard
- [ ] Implement `scripts/scheduler.py` (continuous/scheduled/manual modes, persistent queue worker, bounded concurrency, rate limiting, retries, pause/resume/emergency-stop, crash-recovery checkpointing).
- [ ] Implement unified CLI dispatcher (`scripts/whop_hunter_cli.py` + `scripts/setup.py`) mapping every `/whop-hunter` command (`discover`, `analyze`, `execute`, `clip`, `submit`, `monitor`, `earnings`, `status`, `pause`, `resume`, `stop`, `report`, `dashboard`).
- [ ] Build lightweight optional FastAPI dashboard (`dashboard/app.py`) reading live SQLite state.

## Phase 6: References, Testing, Skill Validation & Release Packaging
- [ ] Write complete reference documentation under `references/` (`whop-api.md`, `campaign-analysis.md`, `clipping-workflow.md`, `submission-workflow.md`, `quality-control.md`, `safety-policy.md`).
- [ ] Write comprehensive automated tests (`tests/test_campaigns.py`, `tests/test_clipping.py`, `tests/test_submission.py`, plus end-to-end integration tests including real FFmpeg video clipping and real Whop webhook verification + live Content Rewards public discovery check).
- [ ] Validate Agent Skills compatibility (YAML frontmatter, Claude Code `.claude-plugin/plugin.json` & `marketplace.json`, Antigravity `.agents/skills/whop-hunter` discovery).
- [ ] Initialize Git repository, prepare release notes (`CHANGELOG.md`), and verify all tests pass with zero skipped critical checks.
