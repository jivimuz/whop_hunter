# Changelog

All notable changes to **Whop Hunter** are documented in this file.

## [1.1.0] - 2026-12-13

### Added
- **One-Command Autonomous Launch (`whop-hunter` / `/whop-hunter`)**: Auto-bootstraps `~/.whop-hunter/config.yaml`, runtime directories, watched source folder (`~/.whop-hunter/sources`), SQLite database, optional live dashboard, and continuous looping in a single command (`--background` / `-d` for detached daemon mode, `--once` for single-cycle runs, `logs` command to tail worker output).
- **Watched Source Folder & Auto-Unblocking**: Automatically detects local authorized videos placed in `~/.whop-hunter/sources` (by campaign ID, external ID, or name slug) and resumes paused `awaiting_source_material` tasks on the next cycle.
- **Resilient Continuous Loop & Multi-Task Cycles**: Transient cycle errors are logged and recovered without terminating the worker; unbounded loops retain bounded history in memory and emit per-cycle progress logs; executes up to `worker.max_tasks_per_cycle` tasks per cycle.

### Fixed
- **Paused Campaign Re-Enqueue Stall**: `enqueue_best_campaign()` now excludes paused/failed campaigns from duplicate re-selection and prioritizes immediately executable campaigns ahead of video campaigns awaiting source footage.
- **Claude Code Plugin Manifests**: Included `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` in the repository root.

## [1.0.0] - 2026-12-13

### Added
- **Whop & Content Rewards Research & Architecture**: Documented verified December 2026 platform architecture (`WHOP_RESEARCH.md`, `ARCHITECTURE.md`, `IMPLEMENTATION_PLAN.md`).
- **Whop Official API v1 Integration Layer**: Rate-limited REST client (`sandbox` default + `production`), idempotency keys, `Api-Version-Date` pinning, and Standard Webhooks v1 `ws_` HMAC-SHA256 signature verification (`scripts/whop_hunter/integrations/whop_client.py`).
- **Live Content Rewards Discovery Engine**: Real public RSC JSON parser for `contentrewards.com/c/discover` and campaign detail pages, plus local JSON/YAML feed importer and JSON Schema validation (`scripts/campaign_discovery.py`).
- **Evidence-Based Campaign Analyzer & Task Classifier**: 5-factor weighted opportunity scorer (25/25/20/15/15) with transparent evidence/confidence tags, hard exclusion filters, and modular task routing (`scripts/campaign_analyzer.py`).
- **4-Stage Video Clipping Engine & QC Gate**: FFmpeg/`ffprobe` pipeline with silence/scene analysis, pluggable Whisper/SRT transcription, smart 9:16 vertical reframing (OpenCV face-centering when installed), dynamic ASS subtitles with keyword highlighting, `-14 LUFS` audio loudness normalization, thumbnail extraction, and automated QC verification with retries (`scripts/video_clipper.py`).
- **Modular Non-Video Task Executors**: Social Media Content, Graphic Design (Pillow PNG), Copywriting, Research briefs, and honest capability boundaries (`scripts/whop_hunter/task_executors.py`).
- **Safety & Approval Policy Guard**: Explicit user approval gates for first-time public posts, binding terms, spending, security changes, and irreversible actions (`scripts/whop_hunter/safety.py`).
- **Submission Manager & Rejection Feedback Loop**: Duplicate SHA-256 prevention, 30-minute Content Rewards SLA validation, status tracking, and persistent `lessons_learned` (`scripts/submission_manager.py`).
- **Strict-Stage Revenue & Profit Tracker**: Separates `estimated`, `pending_review`, `approved`, `cleared_cr`, and `paid_out` with Whop API payout sync and Daily/Weekly/Monthly Markdown reports (`scripts/revenue_tracker.py`).
- **Continuous Resumable Autonomous Scheduler**: SQLite WAL checkpoint recovery, `continuous`/`scheduled`/`manual` modes, `pause`/`resume`/`stop`/`emergency-stop` controls (`scripts/scheduler.py`).
- **Unified `/whop-hunter` CLI & Optional Local FastAPI Dashboard**: Complete slash-command support (`scripts/whop_hunter_cli.py`, `dashboard/app.py`).
- **Agent Skills & Claude Code Plugin Packaging**: Open Agent Skills `SKILL.md`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, and automated test suite (`tests/`).
