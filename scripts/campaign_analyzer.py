#!/usr/bin/env python3
"""Campaign Analyzer, Weighted Opportunity Scorer, and Modular Task Classifier.

Evaluates discovered campaigns transparently:
- Weighted score: Revenue Potential (25%), Acceptance Probability (25%),
  Competition Level (20%), Production Difficulty (15%), Time Efficiency (15%).
- Never fabricates competition numbers or acceptance probabilities; every estimate
  carries explicit `evidence` and `confidence` metadata.
- Hard-excludes expired, budget-depleted, unclear-payment, impossible, or
  negative-expected-return campaigns.
- Classifies campaigns into supported task workflows or honestly flags `unsupported`.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from whop_hunter.ai_provider import AIProviderRouter
from whop_hunter.config import Config
from whop_hunter.storage import Storage

logger = logging.getLogger("whop_hunter.analyzer")

SUPPORTED_TASK_TYPES = (
    "video_clipping",
    "social_media_post",
    "graphic_design",
    "copywriting",
    "research",
    "digital_task",
    "unsupported",
)

IMPOSSIBLE_KEYWORDS = (
    "in-person filming required",
    "must own physical product",
    "ship physical",
    "face-to-face",
    "purchase required to enter",
    "pay to join",
    "fake views",
    "buy views",
    "bot views",
    "spam comments",
)


def classify_campaign_task(campaign: dict[str, Any]) -> tuple[str, list[str]]:
    """Classify a campaign into an executable task workflow with transparent reasoning."""
    blob = " ".join(
        [
            str(campaign.get("name", "")),
            str(campaign.get("description", "")),
            str(campaign.get("category", "")),
            str(campaign.get("submission_instructions", "")),
            " ".join(campaign.get("required_tasks") or []),
            str((campaign.get("required_format") or {}).get("content_type", "")),
        ]
    ).lower()

    reasons: list[str] = []

    # Check honest capability boundaries first
    for phrase in IMPOSSIBLE_KEYWORDS:
        if phrase in blob:
            reasons.append(f"Flagged unsupported requirement phrase: '{phrase}'")
            return "unsupported", reasons

    # Explicit on-camera personal UGC without footage pack cannot be fabricated honestly
    if (
        ("filming yourself" in blob or "film yourself" in blob or "on-camera testimonial" in blob)
        and not campaign.get("source_materials")
    ):
        reasons.append("Requires original on-camera human filming with no authorized footage provided")
        return "unsupported", reasons

    # Video clipping (primary Whop / Content Rewards workflow)
    clip_signals = ("clip", "clipping", "vod", "podcast", "livestream", "stream", "shorts", "reels", "tiktok", "highlight", "footage", "edits")
    if any(tok in blob for tok in clip_signals):
        reasons.append("Matched video clipping / short-form editing signals")
        return "video_clipping", reasons

    # Graphic design
    design_signals = ("thumbnail", "banner", "graphic", "poster", "flyer", "logo design", "ad creative", "promotional image")
    if any(tok in blob for tok in design_signals):
        reasons.append("Matched graphic design deliverable signals")
        return "graphic_design", reasons

    # Copywriting / Writing
    writing_signals = ("article", "blog post", "copywriting", "product description", "newsletter", "script writing", "caption writing")
    if any(tok in blob for tok in writing_signals):
        reasons.append("Matched writing/copy deliverable signals")
        return "copywriting", reasons

    # Research
    research_signals = ("competitor research", "market research", "audience research", "product research", "audit report")
    if any(tok in blob for tok in research_signals):
        reasons.append("Matched structured research deliverable signals")
        return "research", reasons

    # Social media text/promo posts
    social_signals = ("x post", "tweet", "linkedin post", "thread", "social media post", "promotional post")
    if any(tok in blob for tok in social_signals):
        reasons.append("Matched social media post signals")
        return "social_media_post", reasons

    if campaign.get("required_tasks"):
        reasons.append("General digital deliverable with explicit task list")
        return "digital_task", reasons

    reasons.append("Insufficient actionable deliverable specification")
    return "unsupported", reasons


def _check_exclusions(campaign: dict[str, Any], config: Config, task_type: str) -> list[str]:
    """Identify hard exclusion reasons (expired, depleted, unclear payment, impossible, negative ROI)."""
    exclusions: list[str] = []

    status = str(campaign.get("status", "unknown")).lower()
    if status in ("expired", "budget_depleted", "paused"):
        exclusions.append(f"Campaign status is '{status}' (not accepting submissions)")

    deadline = campaign.get("deadline")
    if deadline:
        try:
            dl_dt = datetime.fromisoformat(str(deadline).replace("Z", "+00:00"))
            if dl_dt <= datetime.now(timezone.utc):
                exclusions.append(f"Campaign deadline passed ({deadline})")
        except ValueError:
            pass

    budget_rem = campaign.get("budget_remaining_usd")
    min_budget = float(config.get("scoring.min_budget_remaining_usd", 250.0))
    if budget_rem is not None:
        if budget_rem <= 0:
            exclusions.append("Campaign budget is fully depleted ($0 remaining)")
        elif budget_rem < min_budget:
            exclusions.append(f"Remaining budget (${budget_rem:.2f}) below threshold (${min_budget:.2f})")

    payment_model = str(campaign.get("payment_model", "unknown")).lower()
    cpm = campaign.get("cpm_usd")
    flat_bonus = campaign.get("flat_fee_bonus_usd")
    budget_total = campaign.get("budget_total_usd")

    if payment_model == "unknown":
        exclusions.append("Unclear or unspecified payment structure")
    elif payment_model == "cpm":
        if cpm is None or cpm <= 0:
            exclusions.append("CPM campaign missing positive reward rate")
        else:
            fee_pct = float(campaign.get("creator_fee_pct", 10.0))
            net_cpm = cpm * (1.0 - fee_pct / 100.0)
            min_net_cpm = float(config.get("scoring.min_effective_cpm_usd", 0.50))
            if net_cpm < min_net_cpm:
                exclusions.append(f"Effective net CPM (${net_cpm:.2f}/1K after {fee_pct:.0f}% fee) below minimum (${min_net_cpm:.2f})")
    elif payment_model == "pool" and (budget_total is None or budget_total <= 0):
        exclusions.append("Pool campaign missing total pool budget")
    elif payment_model in ("per_post", "retainer", "fixed_bounty") and not (flat_bonus or cpm or budget_total):
        exclusions.append("Fixed/retainer campaign missing clear payout amount")

    if task_type == "unsupported":
        exclusions.append("Task requires unsupported or prohibited capabilities")

    # Check unrealistic minimum payout view gate if known
    min_payout = campaign.get("min_payout_usd")
    max_views_gate = float(config.get("scoring.max_expected_views_for_review", 15000))
    if payment_model == "cpm" and cpm and cpm > 0 and min_payout and min_payout > 0:
        views_needed = (min_payout / cpm) * 1000.0
        if views_needed > max_views_gate:
            exclusions.append(
                f"Review threshold requires ~{int(views_needed):,} views (min payout ${min_payout:.2f} at ${cpm:.2f}/1K)"
            )

    return exclusions


class CampaignAnalyzer:
    """Scores, ranks, and classifies campaigns with explicit evidence tracking."""

    def __init__(
        self,
        config: Config,
        storage: Storage,
        ai_router: AIProviderRouter | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.ai_router = ai_router or AIProviderRouter(config)
        self.weights = {
            "revenue_potential": float(config.get("scoring.weights.revenue_potential", 0.25)),
            "acceptance_probability": float(config.get("scoring.weights.acceptance_probability", 0.25)),
            "competition_level": float(config.get("scoring.weights.competition_level", 0.20)),
            "production_difficulty": float(config.get("scoring.weights.production_difficulty", 0.15)),
            "time_efficiency": float(config.get("scoring.weights.time_efficiency", 0.15)),
        }

    def _historical_approval_rate(self) -> tuple[float | None, int]:
        subs = self.storage.list_submissions(limit=200)
        decided = [s for s in subs if s["status"] in ("approved", "rejected", "paid")]
        if not decided:
            return None, 0
        approved = sum(1 for s in decided if s["status"] in ("approved", "paid"))
        return approved / len(decided), len(decided)

    def evaluate_campaign(self, campaign: dict[str, Any]) -> dict[str, Any]:
        """Compute transparent multi-factor score, eligibility, and task classification."""
        task_type, task_reasons = classify_campaign_task(campaign)
        exclusions = _check_exclusions(campaign, self.config, task_type)

        # 1. Revenue Potential (0-100)
        rev_score, rev_evidence = self._score_revenue(campaign)

        # 2. Acceptance Probability (0-100) — clearly labeled estimate with evidence
        acc_score, acc_evidence, acc_confidence = self._score_acceptance(campaign)

        # 3. Competition Level (0-100; higher = less crowded / more budget per creator)
        comp_score, comp_evidence, comp_confidence = self._score_competition(campaign)

        # 4. Production Difficulty (0-100; higher = easier / repeatable)
        diff_score, diff_evidence = self._score_production_difficulty(campaign, task_type)

        # 5. Time Efficiency (0-100; higher = better expected return per production hour)
        time_score, time_evidence = self._score_time_efficiency(campaign, task_type, rev_score)

        weighted_total = (
            rev_score * self.weights["revenue_potential"]
            + acc_score * self.weights["acceptance_probability"]
            + comp_score * self.weights["competition_level"]
            + diff_score * self.weights["production_difficulty"]
            + time_score * self.weights["time_efficiency"]
        )

        # Optional LLM brief review enrichment (only when an API provider is configured)
        ai_notes: str | None = None
        ai_resp = self.ai_router.complete(
            tier="fast",
            system_prompt=(
                "You are a concise campaign compliance analyst. Read the campaign brief and return JSON: "
                '{"risk_flags": [str], "recommended_hook_angle": str}. Never invent numbers.'
            ),
            user_prompt=(
                f"Campaign: {campaign.get('name')}\nCreator: {campaign.get('creator')}\n"
                f"Payment: {campaign.get('payment_model')} CPM={campaign.get('cpm_usd')}\n"
                f"Description: {campaign.get('description', '')[:1200]}"
            ),
            expect_json=True,
        )
        if not ai_resp.fallback_used and ai_resp.text:
            parsed = self.ai_router.parse_json_safely(ai_resp.text)
            if isinstance(parsed, dict):
                ai_notes = json.dumps(parsed)

        min_score = float(self.config.get("scoring.min_score_threshold", 55.0))
        eligible = len(exclusions) == 0 and weighted_total >= min_score
        if len(exclusions) == 0 and weighted_total < min_score:
            exclusions.append(f"Composite score ({weighted_total:.1f}) below threshold ({min_score:.1f})")

        breakdown = {
            "weights": self.weights,
            "factors": {
                "revenue_potential": {
                    "score": round(rev_score, 2),
                    "confidence": "observed",
                    "evidence": rev_evidence,
                },
                "acceptance_probability": {
                    "score": round(acc_score, 2),
                    "confidence": acc_confidence,
                    "label": "estimate_from_observed_signals",
                    "evidence": acc_evidence,
                },
                "competition_level": {
                    "score": round(comp_score, 2),
                    "confidence": comp_confidence,
                    "label": "observed_or_neutral_when_missing",
                    "evidence": comp_evidence,
                },
                "production_difficulty": {
                    "score": round(diff_score, 2),
                    "confidence": "estimated",
                    "evidence": diff_evidence,
                },
                "time_efficiency": {
                    "score": round(time_score, 2),
                    "confidence": "estimated",
                    "evidence": time_evidence,
                },
            },
            "task_classification": {
                "task_type": task_type,
                "reasons": task_reasons,
            },
            "ai_brief_notes": ai_notes,
        }

        return {
            "campaign_id": campaign.get("id"),
            "external_id": campaign.get("external_id"),
            "name": campaign.get("name"),
            "task_type": task_type,
            "eligible": eligible,
            "exclusion_reasons": exclusions,
            "score": round(weighted_total, 2),
            "score_breakdown": breakdown,
        }

    def _score_revenue(self, c: dict[str, Any]) -> tuple[float, list[str]]:
        evidence: list[str] = []
        model = str(c.get("payment_model", "unknown")).lower()
        fee_pct = float(c.get("creator_fee_pct", 10.0))
        budget_rem = c.get("budget_remaining_usd")
        budget_tot = c.get("budget_total_usd")
        max_payout = c.get("max_payout_usd")
        flat_bonus = c.get("flat_fee_bonus_usd") or 0.0

        score = 35.0
        if model == "cpm" and c.get("cpm_usd"):
            gross_cpm = float(c["cpm_usd"])
            net_cpm = gross_cpm * (1.0 - fee_pct / 100.0)
            # Map $0.50 -> 40, $1.50 -> 72, $2.50+ -> 92
            score = min(95.0, max(20.0, 24.0 + net_cpm * 32.0))
            evidence.append(f"Gross CPM ${gross_cpm:.2f}/1K -> Net ${net_cpm:.2f}/1K after {fee_pct:.0f}% fee")
        elif model == "pool" and budget_tot:
            score = min(85.0, 45.0 + min(40.0, (float(budget_tot) / 30000.0) * 40.0))
            evidence.append(f"Prize pool total ${float(budget_tot):,.0f} (split by approved views; outcome varies with competition)")
        elif model in ("per_post", "retainer", "fixed_bounty"):
            base_amt = float(flat_bonus or c.get("cpm_usd") or 25.0)
            score = min(92.0, 50.0 + min(42.0, base_amt))
            evidence.append(f"Fixed/retainer payout model (fee {fee_pct:.0f}%)")
        else:
            score = 15.0
            evidence.append("Payment rate missing or unclear")

        if budget_rem is not None:
            if budget_rem >= 10000:
                score = min(100.0, score + 10.0)
                evidence.append(f"Strong remaining budget runway: ${budget_rem:,.0f}")
            elif budget_rem >= 3000:
                score = min(100.0, score + 5.0)
                evidence.append(f"Healthy remaining budget: ${budget_rem:,.0f}")
            elif budget_rem < 1000:
                score = max(10.0, score - 12.0)
                evidence.append(f"Small remaining budget (${budget_rem:,.0f}) increases budget-exhaustion risk")

        if flat_bonus > 0:
            score = min(100.0, score + min(10.0, flat_bonus * 0.5))
            evidence.append(f"Includes flat fee bonus: +${flat_bonus:.2f}/approved post")

        if max_payout is not None and max_payout < 50:
            score = max(10.0, score - 10.0)
            evidence.append(f"Low per-clip cap: ${max_payout:.2f}")
        elif max_payout is not None:
            evidence.append(f"Max payout cap per clip: ${max_payout:,.2f}")

        return score, evidence

    def _score_acceptance(self, c: dict[str, Any]) -> tuple[float, list[str], str]:
        evidence: list[str] = []
        score = 55.0
        confidence = "estimated_low"

        if c.get("creator_verified"):
            score += 12.0
            evidence.append("Verified creator/agency badge observed")
        else:
            evidence.append("Unverified creator badge (neutral/cautious baseline)")

        desc = str(c.get("description") or "").strip()
        if len(desc) >= 80:
            score += 10.0
            evidence.append(f"Detailed campaign brief present ({len(desc)} chars)")
        elif len(desc) >= 25:
            score += 4.0
            evidence.append("Short campaign brief present")
        else:
            score -= 12.0
            evidence.append("Sparse or missing campaign brief increases rejection ambiguity")

        if c.get("source_materials"):
            score += 8.0
            evidence.append(f"{len(c['source_materials'])} public authorized source link(s) provided")

        raw = c.get("raw") or {}
        if raw.get("requiresApplication"):
            score -= 10.0
            evidence.append("Requires manual creator application approval prior to submission")

        min_payout = c.get("min_payout_usd")
        cpm = c.get("cpm_usd")
        if min_payout is not None and cpm and cpm > 0:
            views_req = (min_payout / cpm) * 1000.0
            if views_req <= 3000:
                score += 6.0
                evidence.append(f"Achievable review threshold (~{int(views_req):,} views for ${min_payout:.2f} min payout)")
            elif views_req > 8000:
                score -= 10.0
                evidence.append(f"High review threshold (~{int(views_req):,} views before review queue)")

        hist_rate, sample_n = self._historical_approval_rate()
        if hist_rate is not None and sample_n >= 3:
            score = (score * 0.7) + (hist_rate * 100.0 * 0.3)
            confidence = "estimated_from_history"
            evidence.append(f"Blended with user historical approval rate: {hist_rate*100:.0f}% (n={sample_n})")
        else:
            confidence = "estimated_from_brief_signals"
            evidence.append("No platform-published approval rate; estimate based solely on observable brief signals")

        return min(95.0, max(10.0, score)), evidence, confidence

    def _score_competition(self, c: dict[str, Any]) -> tuple[float, list[str], str]:
        comp = c.get("competition_indicators") or {}
        participants = comp.get("participants_count")
        util_pct = comp.get("budget_utilization_pct")
        budget_rem = c.get("budget_remaining_usd")
        evidence: list[str] = []

        if participants is None and util_pct is None:
            return (
                50.0,
                ["No competition metrics published by source; assigned neutral 50/100 (not fabricated)"],
                "unavailable",
            )

        score = 65.0
        if participants is not None:
            if participants <= 15:
                score += 22.0
                evidence.append(f"Very low observed creator count ({participants} participants)")
            elif participants <= 75:
                score += 10.0
                evidence.append(f"Moderate observed creator count ({participants} participants)")
            elif participants <= 300:
                score -= 5.0
                evidence.append(f"Competitive creator count ({participants} participants)")
            else:
                score -= 20.0
                evidence.append(f"Crowded campaign ({participants} participants)")

            if budget_rem is not None and participants > 0:
                per_creator = budget_rem / participants
                if per_creator >= 250:
                    score += 8.0
                elif per_creator < 25:
                    score -= 12.0
                evidence.append(f"Observed remaining budget per participant: ${per_creator:,.2f}")

        if util_pct is not None:
            if util_pct <= 25:
                score += 8.0
                evidence.append(f"Early-stage budget utilization ({util_pct:.1f}% spent)")
            elif util_pct >= 80:
                score -= 18.0
                evidence.append(f"High budget utilization ({util_pct:.1f}% spent — may deplete before clip matures)")
            else:
                evidence.append(f"Mid-stage budget utilization ({util_pct:.1f}% spent)")

        return min(98.0, max(10.0, score)), evidence, "observed"

    def _score_production_difficulty(self, c: dict[str, Any], task_type: str) -> tuple[float, list[str]]:
        evidence: list[str] = []
        base_by_type = {
            "video_clipping": 76.0,
            "copywriting": 85.0,
            "social_media_post": 84.0,
            "research": 78.0,
            "graphic_design": 74.0,
            "digital_task": 65.0,
            "unsupported": 5.0,
        }
        score = base_by_type.get(task_type, 50.0)
        evidence.append(f"Classified task workflow: {task_type}")

        platforms = c.get("required_platforms") or []
        if len(platforms) >= 3:
            score += 6.0
            evidence.append(f"Multi-platform distribution supported ({', '.join(platforms)}) — single edit reusable across feeds")
        elif platforms:
            evidence.append(f"Target platforms: {', '.join(platforms)}")

        if c.get("source_materials"):
            score += 8.0
            evidence.append("Direct authorized source links included in brief (reduces sourcing time)")
        elif task_type == "video_clipping":
            score -= 6.0
            evidence.append("Source footage requires joining campaign to unlock reference pack")

        return min(95.0, max(5.0, score)), evidence

    def _score_time_efficiency(self, c: dict[str, Any], task_type: str, rev_score: float) -> tuple[float, list[str]]:
        evidence: list[str] = []
        # Repeatable short-form clipping + multi-platform posting yields high leverage per edit hour
        est_minutes = {
            "video_clipping": 12.0,
            "copywriting": 8.0,
            "social_media_post": 6.0,
            "graphic_design": 10.0,
            "research": 20.0,
            "digital_task": 15.0,
            "unsupported": 999.0,
        }.get(task_type, 15.0)

        if est_minutes >= 999:
            return 5.0, ["Unsupported workflow cannot be executed efficiently"]

        efficiency = min(95.0, max(15.0, (rev_score * 0.65) + (35.0 * (10.0 / max(est_minutes, 6.0)))))
        evidence.append(f"Estimated automated production time ~{est_minutes:.0f} min/unit (excluding human review)")
        if len(c.get("required_platforms") or []) >= 2:
            efficiency = min(98.0, efficiency + 6.0)
            evidence.append("Cross-posting one vertical export to multiple platforms improves hourly yield")
        return efficiency, evidence

    def analyze_all(self, *, status: str | None = "active", limit: int = 200) -> list[dict[str, Any]]:
        """Analyze and persist scores/eligibility/classification for stored campaigns."""
        campaigns = self.storage.list_campaigns(status=status, limit=limit)
        results: list[dict[str, Any]] = []
        for camp in campaigns:
            evaluation = self.evaluate_campaign(camp)
            self.storage.update_campaign_analysis(
                int(camp["id"]),
                task_type=evaluation["task_type"],
                eligible=evaluation["eligible"],
                exclusion_reasons=evaluation["exclusion_reasons"],
                score=evaluation["score"],
                score_breakdown=evaluation["score_breakdown"],
            )
            results.append(evaluation)

        results.sort(key=lambda r: (r["eligible"], r["score"]), reverse=True)
        self.storage.log_activity(
            "analyzer",
            "analyze_completed",
            {
                "evaluated": len(results),
                "eligible": sum(1 for r in results if r["eligible"]),
                "top_score": results[0]["score"] if results else None,
            },
        )
        return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Whop Hunter — Analyze & rank discovered campaigns")
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--top", type=int, default=15, help="Number of ranked campaigns to display")
    parser.add_argument("--all", action="store_true", help="Include ineligible campaigns in display")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.load(args.config)
    cfg.ensure_dirs()
    storage = Storage(cfg.get("storage.db_path"))
    analyzer = CampaignAnalyzer(cfg, storage)

    ranked = analyzer.analyze_all(status=None if args.all else "active")
    display = ranked if args.all else [r for r in ranked if r["eligible"]]
    display = display[: args.top]

    if args.as_json:
        print(json.dumps(display, indent=2))
    else:
        print(f"Evaluated {len(ranked)} campaigns | Eligible: {sum(1 for r in ranked if r['eligible'])}")
        for idx, item in enumerate(display, 1):
            flag = "ELIGIBLE" if item["eligible"] else "EXCLUDED"
            print(f"{idx:2d}. [{flag}] {item['score']:5.1f}/100 | {item['task_type']:16s} | #{item['campaign_id']} {item['name']}")
            if item["exclusion_reasons"]:
                print(f"    Exclusions: {'; '.join(item['exclusion_reasons'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
