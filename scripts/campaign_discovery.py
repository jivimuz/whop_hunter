#!/usr/bin/env python3
"""Autonomous Campaign Discovery Engine for Whop Hunter.

Discovers legitimate paid campaigns from:
1. Content Rewards public Discover listings (https://contentrewards.com/c/discover)
2. Configured local JSON/YAML feeds (for private Whop communities or offline testing)
3. Official Whop API v1 account/membership context (when WHOP_API_KEY is configured)

Deduplicates campaigns in persistent SQLite storage and validates records against
resources/campaign-schema.json.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

import jsonschema

# Allow running directly as `python3 scripts/campaign_discovery.py`
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from whop_hunter.config import Config, SKILL_ROOT
from whop_hunter.integrations.content_rewards import ContentRewardsClient
from whop_hunter.integrations.whop_client import WhopAPIClient
from whop_hunter.storage import Storage, utc_now

logger = logging.getLogger("whop_hunter.discovery")
SCHEMA_PATH = SKILL_ROOT / "resources" / "campaign-schema.json"


def load_campaign_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_campaign(campaign: dict[str, Any], schema: dict[str, Any] | None = None) -> list[str]:
    """Validate normalized campaign record against resources/campaign-schema.json."""
    active_schema = schema or load_campaign_schema()
    validator = jsonschema.Draft202012Validator(active_schema)
    return [f"{list(err.path)}: {err.message}" for err in validator.iter_errors(campaign)]


class CampaignDiscoveryEngine:
    """Coordinates multi-source campaign discovery, schema validation, and SQLite persistence."""

    def __init__(
        self,
        config: Config,
        storage: Storage,
        *,
        cr_client: ContentRewardsClient | None = None,
        whop_client: WhopAPIClient | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.cr_client = cr_client or ContentRewardsClient.from_config(config)
        self.whop_client = whop_client or WhopAPIClient.from_config(config)
        self._schema = load_campaign_schema()

    def discover(
        self,
        *,
        include_public_cr: bool = True,
        enrich_top_n: int = 0,
        local_feeds: list[str] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Run a full discovery sweep and persist new/updated campaigns."""
        discovered_raw: list[dict[str, Any]] = []
        errors: list[str] = []

        if include_public_cr:
            try:
                cr_items = self.cr_client.discover_public_campaigns(enrich_top_n=enrich_top_n)
                discovered_raw.extend(cr_items)
            except Exception as exc:
                msg = f"Content Rewards public discovery error: {exc}"
                logger.warning(msg)
                errors.append(msg)

        feed_paths = list(self.config.get("content_rewards.local_feeds", []) or [])
        if local_feeds:
            feed_paths.extend(local_feeds)

        for feed_path in feed_paths:
            try:
                items = ContentRewardsClient.load_local_feed(feed_path)
                discovered_raw.extend(items)
            except Exception as exc:
                msg = f"Local feed '{feed_path}' load error: {exc}"
                logger.warning(msg)
                errors.append(msg)

        # Optional Whop API health / membership check (non-blocking)
        whop_status = self.whop_client.check_health()

        if limit is not None and limit > 0:
            discovered_raw = discovered_raw[:limit]

        inserted = 0
        updated = 0
        invalid = 0
        seen_ids: set[str] = set()
        persisted_ids: list[int] = []

        for camp in discovered_raw:
            ext_id = str(camp.get("external_id", "")).strip()
            if not ext_id or ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)

            val_errors = validate_campaign(camp, self._schema)
            if val_errors:
                invalid += 1
                logger.warning("Skipping invalid campaign '%s': %s", ext_id, "; ".join(val_errors))
                continue

            camp_id, created = self.storage.upsert_campaign(camp)
            persisted_ids.append(camp_id)
            if created:
                inserted += 1
            else:
                updated += 1

        now = utc_now()
        self.storage.update_worker_state(last_discover_at=now)
        summary = {
            "timestamp": now,
            "fetched": len(discovered_raw),
            "inserted": inserted,
            "updated": updated,
            "invalid": invalid,
            "persisted_ids": persisted_ids,
            "whop_api": whop_status,
            "errors": errors,
        }
        self.storage.log_activity("discovery", "discover_completed", summary, level="WARNING" if errors else "INFO")
        return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Whop Hunter — Discover paid campaigns")
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--feed", action="append", default=[], help="Additional local JSON/YAML campaign feed")
    parser.add_argument("--no-public", action="store_true", help="Skip live Content Rewards public Discover fetch")
    parser.add_argument("--enrich", type=int, default=0, help="Fetch detail pages for top N public campaigns")
    parser.add_argument("--limit", type=int, default=None, help="Limit total campaigns ingested")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.load(args.config)
    cfg.ensure_dirs()
    storage = Storage(cfg.get("storage.db_path"))
    engine = CampaignDiscoveryEngine(cfg, storage)

    result = engine.discover(
        include_public_cr=not args.no_public,
        enrich_top_n=args.enrich,
        local_feeds=args.feed,
        limit=args.limit,
    )

    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"Discovery complete: fetched={result['fetched']}, "
            f"inserted={result['inserted']}, updated={result['updated']}, invalid={result['invalid']}"
        )
        if result["errors"]:
            for err in result["errors"]:
                print(f"  [WARN] {err}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
