#!/usr/bin/env python3
"""Revenue, Operating Cost, and Profitability Tracker for Whop Hunter.

Accounting invariants:
- NEVER classifies estimated or promised rewards as received income.
- Strictly distinguishes:
    1. estimated       (projected from views * CPM before brand approval)
    2. pending_review  (submitted, awaiting approval or inside 7-day round / 3-day hold)
    3. approved        (brand approved, net of creator fee)
    4. cleared_cr      (available in Content Rewards balance)
    5. paid_out        (actual completed payout settled via Whop to bank/wallet)
- Net Profit = Actual Completed Payouts (paid_out) - Actual Operating Costs.
- Supports syncing actual completed payouts from official Whop API v1 (`GET /payouts`).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from whop_hunter.config import Config
from whop_hunter.integrations.whop_client import WhopAPIClient, WhopAPIError
from whop_hunter.storage import Storage, utc_now

logger = logging.getLogger("whop_hunter.revenue")


class RevenueTracker:
    """Computes full-funnel metrics, profit, hourly yield, and period reports."""

    def __init__(
        self,
        config: Config,
        storage: Storage,
        whop_client: WhopAPIClient | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.whop_client = whop_client or WhopAPIClient.from_config(config)

    def record_estimated_from_views(
        self,
        *,
        campaign_id: int,
        submission_id: int,
        views: int,
    ) -> dict[str, Any]:
        """Compute and record an ESTIMATED (non-received) reward based on views and campaign CPM."""
        camp = self.storage.get_campaign(campaign_id)
        if not camp:
            raise ValueError(f"Campaign {campaign_id} not found")
        cpm = float(camp.get("cpm_usd") or 0.0)
        fee_pct = float(camp.get("creator_fee_pct", 10.0))
        max_payout = camp.get("max_payout_usd")

        gross = (views / 1000.0) * cpm
        if max_payout is not None:
            gross = min(gross, float(max_payout))
        fee = round(gross * (fee_pct / 100.0), 4)
        gross = round(gross, 4)

        eid = self.storage.record_revenue_entry(
            entry_type="cpm_projection",
            stage="estimated",
            amount_usd=gross,
            fee_usd=fee,
            campaign_id=campaign_id,
            submission_id=submission_id,
            note=f"Estimated from {views:,} views at ${cpm:.2f}/1K ({fee_pct:.0f}% fee; NOT received income)",
        )
        return {
            "entry_id": eid,
            "stage": "estimated",
            "gross_usd": gross,
            "fee_usd": fee,
            "net_estimated_usd": round(gross - fee, 4),
        }

    def record_approved_reward(
        self,
        *,
        amount_usd: float,
        fee_pct: float = 10.0,
        campaign_id: int | None = None,
        submission_id: int | None = None,
        external_ref: str | None = None,
        note: str = "Brand-approved reward",
    ) -> int:
        fee = round(amount_usd * (fee_pct / 100.0), 4)
        return self.storage.record_revenue_entry(
            entry_type="campaign_reward",
            stage="approved",
            amount_usd=amount_usd,
            fee_usd=fee,
            campaign_id=campaign_id,
            submission_id=submission_id,
            external_ref=external_ref,
            note=note,
        )

    def record_completed_payout(
        self,
        *,
        amount_usd: float,
        fee_usd: float = 0.0,
        external_ref: str | None = None,
        note: str = "Completed Whop payout",
    ) -> int:
        return self.storage.record_revenue_entry(
            entry_type="whop_payout",
            stage="paid_out",
            amount_usd=amount_usd,
            fee_usd=fee_usd,
            external_ref=external_ref,
            note=note,
        )

    def sync_whop_payouts(self) -> dict[str, Any]:
        """Pull completed payouts from official Whop API v1 GET /payouts without duplicating entries."""
        if not self.whop_client.is_configured:
            return {"synced": 0, "skipped": True, "reason": "WHOP_API_KEY not configured"}

        try:
            resp = self.whop_client.list_payouts(limit=50)
        except WhopAPIError as exc:
            return {"synced": 0, "skipped": False, "error": str(exc)}

        items = resp.get("data", []) if isinstance(resp, dict) else []
        synced = 0
        with self.storage.transaction() as conn:
            existing_refs = {
                row["external_ref"]
                for row in conn.execute("SELECT external_ref FROM revenue_ledger WHERE external_ref IS NOT NULL").fetchall()
            }

        for item in items:
            pid = str(item.get("id") or "")
            status = str(item.get("status") or "").lower()
            if not pid or pid in existing_refs:
                continue
            if status not in ("completed", "paid", "settled", "succeeded"):
                continue
            amount = float(item.get("amount") or 0.0)
            # Whop API amounts in cents if integer > 1000 or explicit currency unit check
            if isinstance(item.get("amount_cents"), (int, float)):
                amount = float(item["amount_cents"]) / 100.0
            fee = float(item.get("fee") or 0.0)
            self.record_completed_payout(
                amount_usd=amount,
                fee_usd=fee,
                external_ref=pid,
                note=f"Synced from Whop API v1 ({self.whop_client.environment})",
            )
            synced += 1

        return {"synced": synced, "total_fetched": len(items), "environment": self.whop_client.environment}

    def summarize(self, period: str = "all") -> dict[str, Any]:
        """Compute funnel counts, staged earnings, operating costs, net profit, and hourly yield."""
        since_iso: str | None = None
        now_dt = datetime.now(timezone.utc)
        if period == "daily":
            since_iso = (now_dt - timedelta(days=1)).isoformat(timespec="seconds")
        elif period == "weekly":
            since_iso = (now_dt - timedelta(days=7)).isoformat(timespec="seconds")
        elif period == "monthly":
            since_iso = (now_dt - timedelta(days=30)).isoformat(timespec="seconds")
        elif period != "all":
            raise ValueError("period must be one of: daily, weekly, monthly, all")

        with self.storage.transaction() as conn:
            c_where = "WHERE discovered_at >= ?" if since_iso else ""
            c_params = (since_iso,) if since_iso else ()
            campaigns_discovered = conn.execute(f"SELECT COUNT(*) FROM campaigns {c_where}", c_params).fetchone()[0]
            campaigns_selected = conn.execute(
                f"SELECT COUNT(*) FROM campaigns {'WHERE eligible = 1 AND discovered_at >= ?' if since_iso else 'WHERE eligible = 1'}",
                c_params,
            ).fetchone()[0]
            campaigns_joined = conn.execute(
                f"SELECT COUNT(*) FROM campaigns {'WHERE joined = 1 AND updated_at >= ?' if since_iso else 'WHERE joined = 1'}",
                c_params,
            ).fetchone()[0]

            t_where = "WHERE status = 'completed' AND completed_at >= ?" if since_iso else "WHERE status = 'completed'"
            tasks_completed = conn.execute(f"SELECT COUNT(*) FROM tasks {t_where}", c_params).fetchone()[0]

            s_where = "WHERE created_at >= ?" if since_iso else ""
            sub_rows = conn.execute(f"SELECT status, COUNT(*) AS cnt FROM submissions {s_where} GROUP BY status", c_params).fetchall()
            sub_counts = {r["status"]: int(r["cnt"]) for r in sub_rows}

            d_where = "WHERE created_at >= ?" if since_iso else ""
            prod_seconds = conn.execute(
                f"SELECT COALESCE(SUM(production_seconds), 0.0) FROM deliverables {d_where}", c_params
            ).fetchone()[0]

            r_where = "WHERE recorded_at >= ?" if since_iso else ""
            rev_rows = conn.execute(
                f"SELECT stage, COALESCE(SUM(net_amount_usd), 0.0) AS total FROM revenue_ledger {r_where} GROUP BY stage",
                c_params,
            ).fetchall()
            by_stage = {r["stage"]: round(float(r["total"]), 2) for r in rev_rows}

            cost_total = conn.execute(
                f"SELECT COALESCE(SUM(amount_usd), 0.0) FROM operating_costs {r_where}", c_params
            ).fetchone()[0]

        estimated_usd = by_stage.get("estimated", 0.0)
        pending_usd = by_stage.get("pending_review", 0.0)
        approved_usd = by_stage.get("approved", 0.0)
        cleared_cr_usd = by_stage.get("cleared_cr", 0.0)
        actual_payouts_usd = by_stage.get("paid_out", 0.0)
        actual_costs_usd = round(float(cost_total), 2)

        # Strict accounting formula: Net Profit = Actual Received Payouts - Actual Operating Costs
        net_profit_actual = round(actual_payouts_usd - actual_costs_usd, 2)
        estimated_profit = round((actual_payouts_usd + cleared_cr_usd + approved_usd + estimated_usd) - actual_costs_usd, 2)
        prod_hours = round(float(prod_seconds) / 3600.0, 4)
        effective_hourly_actual = round(net_profit_actual / prod_hours, 2) if prod_hours > 0 else 0.0

        return {
            "period": period,
            "since_utc": since_iso,
            "generated_at": utc_now(),
            "funnel": {
                "campaigns_discovered": int(campaigns_discovered),
                "campaigns_selected_eligible": int(campaigns_selected),
                "campaigns_joined": int(campaigns_joined),
                "tasks_completed": int(tasks_completed),
                "submissions_pending": sub_counts.get("pending_review", 0) + sub_counts.get("submitted", 0),
                "submissions_approved": sub_counts.get("approved", 0) + sub_counts.get("paid", 0),
                "submissions_rejected": sub_counts.get("rejected", 0),
                "submissions_by_status": sub_counts,
            },
            "earnings_usd": {
                "estimated_unapproved": estimated_usd,
                "pending_review": pending_usd,
                "approved_rewards": approved_usd,
                "cleared_cr_balance": cleared_cr_usd,
                "actual_completed_payouts": actual_payouts_usd,
            },
            "profitability": {
                "actual_operating_costs_usd": actual_costs_usd,
                "net_profit_actual_usd": net_profit_actual,
                "estimated_profit_including_unpaid_usd": estimated_profit,
                "production_seconds": round(float(prod_seconds), 2),
                "production_hours": prod_hours,
                "effective_hourly_actual_usd": effective_hourly_actual,
                "accounting_note": (
                    "Net Profit uses actual completed payouts minus actual operating costs. "
                    "Estimated and approved rewards are tracked separately until settled."
                ),
            },
        }

    def render_markdown_report(self, period: str = "daily") -> str:
        data = self.summarize(period=period)
        f = data["funnel"]
        e = data["earnings_usd"]
        p = data["profitability"]
        return (
            f"# Whop Hunter — {period.title()} Activity & Revenue Report\n\n"
            f"- **Generated (UTC):** {data['generated_at']}\n"
            f"- **Window Start:** {data['since_utc'] or 'All time'}\n\n"
            f"## Campaign Funnel\n"
            f"| Metric | Count |\n| --- | ---: |\n"
            f"| Campaigns Discovered | {f['campaigns_discovered']} |\n"
            f"| Campaigns Eligible / Selected | {f['campaigns_selected_eligible']} |\n"
            f"| Campaigns Joined | {f['campaigns_joined']} |\n"
            f"| Tasks Completed | {f['tasks_completed']} |\n"
            f"| Submissions Pending | {f['submissions_pending']} |\n"
            f"| Submissions Approved | {f['submissions_approved']} |\n"
            f"| Submissions Rejected | {f['submissions_rejected']} |\n\n"
            f"## Earnings Breakdown (Strict Stage Accounting)\n"
            f"| Stage | Amount (USD) | Classification |\n| --- | ---: | --- |\n"
            f"| Estimated (Views Projection) | \\${e['estimated_unapproved']:.2f} | Unapproved estimate |\n"
            f"| Pending Review / Hold | \\${e['pending_review']:.2f} | Awaiting settlement |\n"
            f"| Approved Rewards | \\${e['approved_rewards']:.2f} | Approved, not yet withdrawn |\n"
            f"| Cleared CR Balance | \\${e['cleared_cr_balance']:.2f} | Ready to withdraw to Whop |\n"
            f"| **Actual Completed Payouts** | **\\${e['actual_completed_payouts']:.2f}** | **Received income** |\n\n"
            f"## Profitability\n"
            f"- **Actual Operating Costs:** \\${p['actual_operating_costs_usd']:.2f}\n"
            f"- **Actual Net Profit:** \\${p['net_profit_actual_usd']:.2f}\n"
            f"- **Estimated Profit (incl. unpaid):** \\${p['estimated_profit_including_unpaid_usd']:.2f}\n"
            f"- **Production Time:** {p['production_hours']:.2f} hours ({p['production_seconds']:.0f}s)\n"
            f"- **Effective Hourly Earnings (Actual):** \\${p['effective_hourly_actual_usd']:.2f}/hr\n"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Whop Hunter — Revenue & Profitability Tracker")
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--period", choices=["daily", "weekly", "monthly", "all"], default="all")
    parser.add_argument("--sync-whop", action="store_true", help="Sync completed payouts from Whop API v1")
    parser.add_argument("--markdown", action="store_true", help="Output formatted Markdown report")
    args = parser.parse_args(argv)

    cfg = Config.load(args.config)
    cfg.ensure_dirs()
    storage = Storage(cfg.get("storage.db_path"))
    tracker = RevenueTracker(cfg, storage)

    if args.sync_whop:
        sync_res = tracker.sync_whop_payouts()
        print("Whop Sync:", json.dumps(sync_res))

    if args.markdown:
        print(tracker.render_markdown_report(period=args.period))
    else:
        print(json.dumps(tracker.summarize(period=args.period), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
