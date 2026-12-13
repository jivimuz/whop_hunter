"""Persistent SQLite WAL storage for campaigns, task queues, deliverables, submissions, revenue, and approvals."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    creator TEXT NOT NULL,
    creator_verified INTEGER NOT NULL DEFAULT 0,
    category TEXT DEFAULT '',
    description TEXT DEFAULT '',
    payment_model TEXT NOT NULL DEFAULT 'unknown',
    currency TEXT NOT NULL DEFAULT 'USD',
    cpm_usd REAL,
    cpm_max_usd REAL,
    flat_fee_bonus_usd REAL,
    creator_fee_pct REAL NOT NULL DEFAULT 10.0,
    budget_total_usd REAL,
    budget_spent_usd REAL,
    budget_remaining_usd REAL,
    min_payout_usd REAL,
    max_payout_usd REAL,
    deadline TEXT,
    required_platforms_json TEXT NOT NULL DEFAULT '[]',
    required_tasks_json TEXT NOT NULL DEFAULT '[]',
    eligibility_json TEXT NOT NULL DEFAULT '[]',
    restrictions_json TEXT NOT NULL DEFAULT '[]',
    required_format_json TEXT NOT NULL DEFAULT '{}',
    submission_instructions TEXT DEFAULT '',
    performance_requirements TEXT DEFAULT '',
    source_materials_json TEXT NOT NULL DEFAULT '[]',
    competition_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    task_type TEXT DEFAULT 'unclassified',
    eligible INTEGER,
    exclusion_reasons_json TEXT NOT NULL DEFAULT '[]',
    score REAL,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    joined INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT NOT NULL DEFAULT '{}',
    discovered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_campaigns_status_score ON campaigns(status, score DESC);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    task_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    priority REAL NOT NULL DEFAULT 0.0,
    checkpoint_step TEXT NOT NULL DEFAULT 'init',
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    worker_id TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    next_retry_at TEXT,
    last_error TEXT,
    started_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_priority ON tasks(status, priority DESC);

CREATE TABLE IF NOT EXISTS deliverables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    deliverable_type TEXT NOT NULL,
    file_path TEXT NOT NULL,
    thumbnail_path TEXT,
    subtitle_path TEXT,
    content_hash TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    qc_passed INTEGER NOT NULL DEFAULT 0,
    qc_report_json TEXT NOT NULL DEFAULT '{}',
    production_seconds REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_deliverables_hash ON deliverables(campaign_id, content_hash);

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    deliverable_id INTEGER REFERENCES deliverables(id) ON DELETE SET NULL,
    platform TEXT NOT NULL,
    external_submission_id TEXT,
    post_url TEXT,
    caption TEXT DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    posted_at TEXT,
    submitted_at TEXT,
    sla_within_30_min INTEGER,
    status TEXT NOT NULL DEFAULT 'prepared',
    views_count INTEGER NOT NULL DEFAULT 0,
    rejection_reason TEXT,
    appeal_submitted INTEGER NOT NULL DEFAULT 0,
    last_checked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_submissions_status ON submissions(status);

CREATE TABLE IF NOT EXISTS revenue_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER REFERENCES campaigns(id) ON DELETE SET NULL,
    submission_id INTEGER REFERENCES submissions(id) ON DELETE SET NULL,
    entry_type TEXT NOT NULL,
    stage TEXT NOT NULL,
    amount_usd REAL NOT NULL,
    fee_usd REAL NOT NULL DEFAULT 0.0,
    net_amount_usd REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    external_ref TEXT,
    note TEXT DEFAULT '',
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_revenue_stage_date ON revenue_ledger(stage, recorded_at);

CREATE TABLE IF NOT EXISTS operating_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER REFERENCES campaigns(id) ON DELETE SET NULL,
    task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    category TEXT NOT NULL,
    amount_usd REAL NOT NULL,
    units REAL DEFAULT 0.0,
    note TEXT DEFAULT '',
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_type TEXT NOT NULL,
    target_ref TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    approved_by TEXT,
    scope TEXT NOT NULL DEFAULT 'single',
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS lessons_learned (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER REFERENCES campaigns(id) ON DELETE SET NULL,
    submission_id INTEGER REFERENCES submissions(id) ON DELETE SET NULL,
    category TEXT NOT NULL,
    rejection_reason TEXT NOT NULL,
    remediation TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS worker_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL DEFAULT 'stopped',
    current_campaign_id INTEGER,
    current_task_id INTEGER,
    heartbeat_at TEXT,
    last_discover_at TEXT,
    last_monitor_at TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL DEFAULT 'INFO',
    component TEXT NOT NULL,
    event TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_activity_created ON activity_log(created_at DESC);
"""


class Storage:
    """Thread-safe SQLite repository backing all Whop Hunter workflows."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            now = utc_now()
            conn.execute(
                """
                INSERT OR IGNORE INTO worker_state (id, mode, status, updated_at)
                VALUES (1, 'manual', 'stopped', ?)
                """,
                (now,),
            )

    # ------------------------------------------------------------------
    # Activity Logging
    # ------------------------------------------------------------------
    def log_activity(
        self,
        component: str,
        event: str,
        details: dict[str, Any] | None = None,
        level: str = "INFO",
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO activity_log (level, component, event, details_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (level.upper(), component, event, json.dumps(details or {}, default=str), utc_now()),
            )

    def get_recent_activity(self, limit: int = 50, level: str | None = None) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            if level:
                rows = conn.execute(
                    "SELECT * FROM activity_log WHERE level = ? ORDER BY id DESC LIMIT ?",
                    (level.upper(), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM activity_log ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json", "{}"))
            result.append(item)
        return result

    # ------------------------------------------------------------------
    # Campaigns
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_campaign(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["creator_verified"] = bool(d["creator_verified"])
        d["joined"] = bool(d["joined"])
        d["eligible"] = None if d["eligible"] is None else bool(d["eligible"])
        for col, key in (
            ("required_platforms_json", "required_platforms"),
            ("required_tasks_json", "required_tasks"),
            ("eligibility_json", "eligibility_requirements"),
            ("restrictions_json", "content_restrictions"),
            ("required_format_json", "required_format"),
            ("source_materials_json", "source_materials"),
            ("competition_json", "competition_indicators"),
            ("exclusion_reasons_json", "exclusion_reasons"),
            ("score_breakdown_json", "score_breakdown"),
            ("raw_json", "raw"),
        ):
            raw_val = d.pop(col, "{}")
            try:
                d[key] = json.loads(raw_val)
            except json.JSONDecodeError:
                d[key] = {}
        return d

    def upsert_campaign(self, campaign: dict[str, Any]) -> tuple[int, bool]:
        """Insert or update a campaign by external_id. Returns (campaign_id, created)."""
        now = utc_now()
        discovered_at = campaign.get("discovered_at") or now
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM campaigns WHERE external_id = ?",
                (campaign["external_id"],),
            ).fetchone()

            params = {
                "external_id": campaign["external_id"],
                "source": campaign.get("source", "manual"),
                "name": campaign["name"],
                "url": campaign["url"],
                "creator": campaign.get("creator", "Unknown"),
                "creator_verified": int(bool(campaign.get("creator_verified", False))),
                "category": campaign.get("category", ""),
                "description": campaign.get("description", ""),
                "payment_model": campaign.get("payment_model", "unknown"),
                "currency": campaign.get("currency", "USD"),
                "cpm_usd": campaign.get("cpm_usd"),
                "cpm_max_usd": campaign.get("cpm_max_usd"),
                "flat_fee_bonus_usd": campaign.get("flat_fee_bonus_usd"),
                "creator_fee_pct": float(campaign.get("creator_fee_pct", 10.0)),
                "budget_total_usd": campaign.get("budget_total_usd"),
                "budget_spent_usd": campaign.get("budget_spent_usd"),
                "budget_remaining_usd": campaign.get("budget_remaining_usd"),
                "min_payout_usd": campaign.get("min_payout_usd"),
                "max_payout_usd": campaign.get("max_payout_usd"),
                "deadline": campaign.get("deadline"),
                "required_platforms_json": json.dumps(campaign.get("required_platforms", [])),
                "required_tasks_json": json.dumps(campaign.get("required_tasks", [])),
                "eligibility_json": json.dumps(campaign.get("eligibility_requirements", [])),
                "restrictions_json": json.dumps(campaign.get("content_restrictions", [])),
                "required_format_json": json.dumps(campaign.get("required_format", {})),
                "submission_instructions": campaign.get("submission_instructions", ""),
                "performance_requirements": campaign.get("performance_requirements", ""),
                "source_materials_json": json.dumps(campaign.get("source_materials", [])),
                "competition_json": json.dumps(campaign.get("competition_indicators", {})),
                "status": campaign.get("status", "active"),
                "raw_json": json.dumps(campaign.get("raw", {}), default=str),
                "discovered_at": discovered_at,
                "updated_at": now,
            }

            if existing:
                conn.execute(
                    """
                    UPDATE campaigns SET
                        source=:source, name=:name, url=:url, creator=:creator,
                        creator_verified=:creator_verified, category=:category,
                        description=:description, payment_model=:payment_model,
                        currency=:currency, cpm_usd=:cpm_usd, cpm_max_usd=:cpm_max_usd,
                        flat_fee_bonus_usd=:flat_fee_bonus_usd, creator_fee_pct=:creator_fee_pct,
                        budget_total_usd=:budget_total_usd, budget_spent_usd=:budget_spent_usd,
                        budget_remaining_usd=:budget_remaining_usd, min_payout_usd=:min_payout_usd,
                        max_payout_usd=:max_payout_usd, deadline=:deadline,
                        required_platforms_json=:required_platforms_json,
                        required_tasks_json=:required_tasks_json,
                        eligibility_json=:eligibility_json,
                        restrictions_json=:restrictions_json,
                        required_format_json=:required_format_json,
                        submission_instructions=:submission_instructions,
                        performance_requirements=:performance_requirements,
                        source_materials_json=:source_materials_json,
                        competition_json=:competition_json,
                        status=:status, raw_json=:raw_json, updated_at=:updated_at
                    WHERE external_id=:external_id
                    """,
                    params,
                )
                return int(existing["id"]), False

            cur = conn.execute(
                """
                INSERT INTO campaigns (
                    external_id, source, name, url, creator, creator_verified,
                    category, description, payment_model, currency, cpm_usd, cpm_max_usd,
                    flat_fee_bonus_usd, creator_fee_pct, budget_total_usd, budget_spent_usd,
                    budget_remaining_usd, min_payout_usd, max_payout_usd, deadline,
                    required_platforms_json, required_tasks_json, eligibility_json,
                    restrictions_json, required_format_json, submission_instructions,
                    performance_requirements, source_materials_json, competition_json,
                    status, raw_json, discovered_at, updated_at
                ) VALUES (
                    :external_id, :source, :name, :url, :creator, :creator_verified,
                    :category, :description, :payment_model, :currency, :cpm_usd, :cpm_max_usd,
                    :flat_fee_bonus_usd, :creator_fee_pct, :budget_total_usd, :budget_spent_usd,
                    :budget_remaining_usd, :min_payout_usd, :max_payout_usd, :deadline,
                    :required_platforms_json, :required_tasks_json, :eligibility_json,
                    :restrictions_json, :required_format_json, :submission_instructions,
                    :performance_requirements, :source_materials_json, :competition_json,
                    :status, :raw_json, :discovered_at, :updated_at
                )
                """,
                params,
            )
            return int(cur.lastrowid), True

    def update_campaign_analysis(
        self,
        campaign_id: int,
        *,
        task_type: str,
        eligible: bool,
        exclusion_reasons: list[str],
        score: float,
        score_breakdown: dict[str, Any],
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE campaigns
                SET task_type = ?, eligible = ?, exclusion_reasons_json = ?,
                    score = ?, score_breakdown_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    task_type,
                    int(eligible),
                    json.dumps(exclusion_reasons),
                    round(score, 2),
                    json.dumps(score_breakdown),
                    utc_now(),
                    campaign_id,
                ),
            )

    def mark_campaign_joined(self, campaign_id: int, joined: bool = True) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE campaigns SET joined = ?, updated_at = ? WHERE id = ?",
                (int(joined), utc_now(), campaign_id),
            )

    def get_campaign(self, campaign_id: int) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        return self._decode_campaign(row) if row else None

    def get_campaign_by_external_id(self, external_id: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM campaigns WHERE external_id = ?", (external_id,)
            ).fetchone()
        return self._decode_campaign(row) if row else None

    def list_campaigns(
        self,
        *,
        status: str | None = None,
        eligible_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if eligible_only:
            clauses.append("eligible = 1")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM campaigns {where_sql} ORDER BY COALESCE(score, -1) DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.transaction() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._decode_campaign(r) for r in rows]

    # ------------------------------------------------------------------
    # Persistent Task Queue & Checkpoints
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_task(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["checkpoint"] = json.loads(d.pop("checkpoint_json", "{}"))
        return d

    def create_task(
        self,
        campaign_id: int,
        task_type: str,
        priority: float = 0.0,
        max_retries: int = 3,
        checkpoint: dict[str, Any] | None = None,
    ) -> int:
        now = utc_now()
        with self.transaction() as conn:
            # Avoid duplicate active tasks for the same campaign
            existing = conn.execute(
                """
                SELECT id FROM tasks
                WHERE campaign_id = ?
                  AND status NOT IN ('completed', 'failed', 'rejected', 'canceled')
                LIMIT 1
                """,
                (campaign_id,),
            ).fetchone()
            if existing:
                return int(existing["id"])

            cur = conn.execute(
                """
                INSERT INTO tasks (
                    campaign_id, task_type, status, priority, checkpoint_step,
                    checkpoint_json, max_retries, created_at, updated_at
                ) VALUES (?, ?, 'queued', ?, 'init', ?, ?, ?, ?)
                """,
                (
                    campaign_id,
                    task_type,
                    priority,
                    json.dumps(checkpoint or {}),
                    max_retries,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._decode_task(row) if row else None

    def list_tasks(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY priority DESC, id ASC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._decode_task(r) for r in rows]

    def update_task_checkpoint(
        self,
        task_id: int,
        *,
        status: str | None = None,
        checkpoint_step: str | None = None,
        checkpoint: dict[str, Any] | None = None,
        worker_id: str | None = None,
        last_error: str | None = None,
        increment_retry: bool = False,
        next_retry_at: str | None = None,
    ) -> None:
        now = utc_now()
        with self.transaction() as conn:
            current = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not current:
                raise ValueError(f"Task {task_id} not found")

            new_status = status or current["status"]
            new_step = checkpoint_step or current["checkpoint_step"]
            merged_cp = json.loads(current["checkpoint_json"] or "{}")
            if checkpoint:
                merged_cp.update(checkpoint)
            retry_count = current["retry_count"] + (1 if increment_retry else 0)
            started_at = current["started_at"] or (now if new_status not in ("queued",) else None)
            completed_at = now if new_status in ("completed", "failed", "rejected") else current["completed_at"]

            conn.execute(
                """
                UPDATE tasks SET
                    status = ?, checkpoint_step = ?, checkpoint_json = ?,
                    worker_id = COALESCE(?, worker_id),
                    retry_count = ?, next_retry_at = ?, last_error = ?,
                    started_at = ?, completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status,
                    new_step,
                    json.dumps(merged_cp, default=str),
                    worker_id,
                    retry_count,
                    next_retry_at,
                    last_error,
                    started_at,
                    completed_at,
                    now,
                    task_id,
                ),
            )

    def fetch_next_resumable_task(self) -> dict[str, Any] | None:
        """Fetch highest-priority queued or interrupted/retry-ready task for execution."""
        now = utc_now()
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT * FROM tasks
                WHERE status IN ('queued', 'analyzing', 'producing', 'qc_pending', 'approved', 'submitting')
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                ORDER BY
                    CASE WHEN status IN ('analyzing', 'producing', 'qc_pending', 'approved', 'submitting') THEN 0 ELSE 1 END,
                    priority DESC,
                    id ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
        return self._decode_task(row) if row else None

    # ------------------------------------------------------------------
    # Deliverables
    # ------------------------------------------------------------------
    def record_deliverable(
        self,
        *,
        campaign_id: int,
        task_id: int | None,
        deliverable_type: str,
        file_path: str,
        content_hash: str,
        thumbnail_path: str | None = None,
        subtitle_path: str | None = None,
        metadata: dict[str, Any] | None = None,
        qc_passed: bool = False,
        qc_report: dict[str, Any] | None = None,
        production_seconds: float = 0.0,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO deliverables (
                    task_id, campaign_id, deliverable_type, file_path,
                    thumbnail_path, subtitle_path, content_hash, metadata_json,
                    qc_passed, qc_report_json, production_seconds, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    campaign_id,
                    deliverable_type,
                    file_path,
                    thumbnail_path,
                    subtitle_path,
                    content_hash,
                    json.dumps(metadata or {}, default=str),
                    int(qc_passed),
                    json.dumps(qc_report or {}, default=str),
                    production_seconds,
                    utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def has_duplicate_deliverable(
        self,
        campaign_id: int,
        content_hash: str,
        *,
        exclude_submission_id: int | None = None,
    ) -> bool:
        with self.transaction() as conn:
            if exclude_submission_id is not None:
                row = conn.execute(
                    """
                    SELECT 1 FROM deliverables d
                    JOIN submissions s ON s.deliverable_id = d.id
                    WHERE d.campaign_id = ? AND d.content_hash = ?
                      AND s.id != ?
                      AND s.status NOT IN ('prepared', 'rejected', 'canceled')
                    LIMIT 1
                    """,
                    (campaign_id, content_hash, exclude_submission_id),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT 1 FROM deliverables d
                    JOIN submissions s ON s.deliverable_id = d.id
                    WHERE d.campaign_id = ? AND d.content_hash = ?
                      AND s.status NOT IN ('prepared', 'rejected', 'canceled')
                    LIMIT 1
                    """,
                    (campaign_id, content_hash),
                ).fetchone()
        return row is not None

    def get_deliverable(self, deliverable_id: int) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["qc_passed"] = bool(d["qc_passed"])
        d["metadata"] = json.loads(d.pop("metadata_json", "{}"))
        d["qc_report"] = json.loads(d.pop("qc_report_json", "{}"))
        return d

    def list_deliverables(self, campaign_id: int | None = None) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            if campaign_id is not None:
                rows = conn.execute(
                    "SELECT * FROM deliverables WHERE campaign_id = ? ORDER BY id DESC",
                    (campaign_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM deliverables ORDER BY id DESC").fetchall()
        out = []
        for row in rows:
            d = dict(row)
            d["qc_passed"] = bool(d["qc_passed"])
            d["metadata"] = json.loads(d.pop("metadata_json", "{}"))
            d["qc_report"] = json.loads(d.pop("qc_report_json", "{}"))
            out.append(d)
        return out

    # ------------------------------------------------------------------
    # Submissions & Lessons Learned
    # ------------------------------------------------------------------
    def create_submission(
        self,
        *,
        campaign_id: int,
        deliverable_id: int | None,
        platform: str,
        caption: str = "",
        metadata: dict[str, Any] | None = None,
        post_url: str | None = None,
        external_submission_id: str | None = None,
        posted_at: str | None = None,
        submitted_at: str | None = None,
        sla_within_30_min: bool | None = None,
        status: str = "prepared",
    ) -> int:
        now = utc_now()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO submissions (
                    campaign_id, deliverable_id, platform, external_submission_id,
                    post_url, caption, metadata_json, posted_at, submitted_at,
                    sla_within_30_min, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    campaign_id,
                    deliverable_id,
                    platform,
                    external_submission_id,
                    post_url,
                    caption,
                    json.dumps(metadata or {}, default=str),
                    posted_at,
                    submitted_at,
                    None if sla_within_30_min is None else int(sla_within_30_min),
                    status,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def update_submission(
        self,
        submission_id: int,
        *,
        status: str | None = None,
        post_url: str | None = None,
        external_submission_id: str | None = None,
        views_count: int | None = None,
        rejection_reason: str | None = None,
        submitted_at: str | None = None,
        sla_within_30_min: bool | None = None,
    ) -> None:
        now = utc_now()
        with self.transaction() as conn:
            cur = conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            if not cur:
                raise ValueError(f"Submission {submission_id} not found")
            conn.execute(
                """
                UPDATE submissions SET
                    status = ?, post_url = ?, external_submission_id = ?,
                    views_count = ?, rejection_reason = ?, submitted_at = ?,
                    sla_within_30_min = ?, last_checked_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status or cur["status"],
                    post_url if post_url is not None else cur["post_url"],
                    external_submission_id if external_submission_id is not None else cur["external_submission_id"],
                    views_count if views_count is not None else cur["views_count"],
                    rejection_reason if rejection_reason is not None else cur["rejection_reason"],
                    submitted_at if submitted_at is not None else cur["submitted_at"],
                    cur["sla_within_30_min"] if sla_within_30_min is None else int(sla_within_30_min),
                    now,
                    now,
                    submission_id,
                ),
            )

    def list_submissions(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM submissions WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM submissions ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        out = []
        for row in rows:
            d = dict(row)
            d["metadata"] = json.loads(d.pop("metadata_json", "{}"))
            d["sla_within_30_min"] = None if d["sla_within_30_min"] is None else bool(d["sla_within_30_min"])
            out.append(d)
        return out

    def get_submission(self, submission_id: int) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["metadata"] = json.loads(d.pop("metadata_json", "{}"))
        d["sla_within_30_min"] = None if d["sla_within_30_min"] is None else bool(d["sla_within_30_min"])
        return d

    def record_lesson(
        self,
        *,
        campaign_id: int | None,
        submission_id: int | None,
        category: str,
        rejection_reason: str,
        remediation: str,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO lessons_learned (
                    campaign_id, submission_id, category, rejection_reason, remediation, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (campaign_id, submission_id, category, rejection_reason, remediation, utc_now()),
            )
            return int(cur.lastrowid)

    def list_lessons(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM lessons_learned ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Revenue & Operating Costs
    # ------------------------------------------------------------------
    def record_revenue_entry(
        self,
        *,
        entry_type: str,
        stage: str,
        amount_usd: float,
        fee_usd: float = 0.0,
        campaign_id: int | None = None,
        submission_id: int | None = None,
        currency: str = "USD",
        external_ref: str | None = None,
        note: str = "",
    ) -> int:
        """Record a revenue entry with strict stage classification."""
        valid_stages = {"estimated", "pending_review", "approved", "cleared_cr", "paid_out", "reversed"}
        if stage not in valid_stages:
            raise ValueError(f"Invalid revenue stage '{stage}'. Must be one of {sorted(valid_stages)}")
        net_amount = round(float(amount_usd) - float(fee_usd), 4)
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO revenue_ledger (
                    campaign_id, submission_id, entry_type, stage, amount_usd,
                    fee_usd, net_amount_usd, currency, external_ref, note, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    campaign_id,
                    submission_id,
                    entry_type,
                    stage,
                    round(float(amount_usd), 4),
                    round(float(fee_usd), 4),
                    net_amount,
                    currency,
                    external_ref,
                    note,
                    utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def record_operating_cost(
        self,
        *,
        category: str,
        amount_usd: float,
        campaign_id: int | None = None,
        task_id: int | None = None,
        units: float = 0.0,
        note: str = "",
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO operating_costs (
                    campaign_id, task_id, category, amount_usd, units, note, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (campaign_id, task_id, category, round(float(amount_usd), 4), float(units), note, utc_now()),
            )
            return int(cur.lastrowid)

    # ------------------------------------------------------------------
    # Approvals
    # ------------------------------------------------------------------
    def record_approval(
        self,
        *,
        action_type: str,
        target_ref: str,
        approved: bool,
        approved_by: str = "user",
        scope: str = "single",
        details: dict[str, Any] | None = None,
    ) -> int:
        now = utc_now()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO approvals (
                    action_type, target_ref, approved, approved_by, scope,
                    details_json, created_at, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_type,
                    target_ref,
                    int(approved),
                    approved_by,
                    scope,
                    json.dumps(details or {}, default=str),
                    now,
                    now if approved else None,
                ),
            )
            return int(cur.lastrowid)

    def has_approval(self, action_type: str, target_ref: str) -> bool:
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM approvals
                WHERE action_type = ?
                  AND approved = 1
                  AND (target_ref = ? OR scope = 'policy')
                LIMIT 1
                """,
                (action_type, target_ref),
            ).fetchone()
        return row is not None

    def count_published_submissions(self) -> int:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM submissions WHERE status IN ('submitted', 'pending_review', 'approved', 'paid')"
            ).fetchone()
        return int(row["cnt"]) if row else 0

    # ------------------------------------------------------------------
    # Worker Control State
    # ------------------------------------------------------------------
    def get_worker_state(self) -> dict[str, Any]:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM worker_state WHERE id = 1").fetchone()
        return dict(row) if row else {"mode": "manual", "status": "stopped"}

    def update_worker_state(
        self,
        *,
        mode: str | None = None,
        status: str | None = None,
        current_campaign_id: int | None = None,
        current_task_id: int | None = None,
        clear_current: bool = False,
        heartbeat: bool = False,
        last_discover_at: str | None = None,
        last_monitor_at: str | None = None,
        last_error: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as conn:
            cur = conn.execute("SELECT * FROM worker_state WHERE id = 1").fetchone()
            c_camp = None if clear_current else (current_campaign_id if current_campaign_id is not None else cur["current_campaign_id"])
            c_task = None if clear_current else (current_task_id if current_task_id is not None else cur["current_task_id"])
            conn.execute(
                """
                UPDATE worker_state SET
                    mode = ?, status = ?, current_campaign_id = ?, current_task_id = ?,
                    heartbeat_at = ?, last_discover_at = ?, last_monitor_at = ?,
                    last_error = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    mode or cur["mode"],
                    status or cur["status"],
                    c_camp,
                    c_task,
                    now if heartbeat else cur["heartbeat_at"],
                    last_discover_at or cur["last_discover_at"],
                    last_monitor_at or cur["last_monitor_at"],
                    last_error if last_error is not None else cur["last_error"],
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM worker_state WHERE id = 1").fetchone()
        return dict(row)
