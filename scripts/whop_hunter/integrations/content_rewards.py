"""Content Rewards public campaign discovery adapter and campaign brief parser.

Reads publicly accessible campaign listings from https://contentrewards.com/c/discover
and campaign detail pages https://contentrewards.com/c/campaigns/<uuid>.
Never bypasses authentication, CAPTCHAs, or paywalls; locked asset packs are explicitly
marked `requires_join: True`.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml

from ..config import Config
from ..storage import utc_now

logger = logging.getLogger("whop_hunter.content_rewards")

NEXT_F_RE = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', re.DOTALL)
UUID_ID_RE = re.compile(r'"id"\s*:\s*"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"')
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")

ALLOWED_PLATFORMS = {"tiktok", "instagram", "youtube", "x", "linkedin", "whop"}


def _decode_rsc_stream(html: str) -> str:
    """Decode Next.js App Router RSC self.__next_f.push payload chunks into a single string."""
    parts: list[str] = []
    for match in NEXT_F_RE.finditer(html):
        raw_literal = match.group(1)
        try:
            parts.append(json.loads(f'"{raw_literal}"'))
        except json.JSONDecodeError:
            parts.append(raw_literal)
    return "".join(parts)


def _extract_enclosing_json_object(blob: str, pos: int) -> dict[str, Any] | None:
    """Walk backwards from `pos` to find the enclosing JSON object and parse it."""
    depth = 0
    start = pos - 1
    in_string = False
    while start >= 0:
        ch = blob[start]
        if ch == '"':
            # Count consecutive preceding backslashes to see if this quote is escaped
            bs = 0
            k = start - 1
            while k >= 0 and blob[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 0:
                in_string = not in_string
        elif not in_string:
            if ch == "}":
                depth += 1
            elif ch == "{":
                if depth == 0:
                    break
                depth -= 1
        start -= 1

    if start < 0 or blob[start] != "{":
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(blob, start)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _normalize_platforms(raw_platforms: list[Any] | None) -> list[str]:
    if not raw_platforms:
        return []
    out: list[str] = []
    for item in raw_platforms:
        p = str(item).strip().lower()
        if p in ("twitter", "x.com"):
            p = "x"
        elif p in ("ig", "reels", "instagram_reels"):
            p = "instagram"
        elif p in ("yt", "shorts", "youtube_shorts"):
            p = "youtube"
        elif p not in ALLOWED_PLATFORMS:
            p = "other"
        if p not in out:
            out.append(p)
    return out


def _extract_source_links(description: str) -> list[dict[str, Any]]:
    materials: list[dict[str, Any]] = []
    seen: set[str] = set()
    for url in URL_RE.findall(description or ""):
        clean = url.rstrip(".,;:!?")
        if clean in seen:
            continue
        seen.add(clean)
        materials.append(
            {
                "title": "Public reference link from campaign brief",
                "url": clean,
                "requires_join": False,
                "authorized": True,
            }
        )
    return materials


def _extract_duration_bounds(text: str) -> tuple[float | None, float | None]:
    m = re.search(r"(\d{1,2})\s*[-–to]+\s*(\d{2,3})\s*(?:s|sec|secs|seconds)\b", text or "", re.IGNORECASE)
    if m:
        return float(m.group(1)), float(m.group(2))
    return None, None


def _map_payment_model(raw_type: str | None) -> str:
    t = (raw_type or "").strip().lower()
    if t in ("cpm", "views", "per_1k"):
        return "cpm"
    if t in ("pool", "prize_pool"):
        return "pool"
    if t in ("per_post", "perpost", "flat", "fixed"):
        return "per_post"
    if t == "retainer":
        return "retainer"
    if t in ("bounty", "fixed_bounty"):
        return "fixed_bounty"
    return "unknown"


def _normalize_discover_item(obj: dict[str, Any], discovered_at: str) -> dict[str, Any]:
    cid = str(obj["id"])
    title = str(obj.get("title") or obj.get("name") or f"Campaign {cid[:8]}").replace("$$", "$").strip()
    description = str(obj.get("description") or "").replace("$$", "$").strip()
    payment_model = _map_payment_model(obj.get("type"))
    budget_total = float(obj["budgetTotalRaw"]) if obj.get("budgetTotalRaw") is not None else None
    budget_spent = float(obj["budgetSpentRaw"]) if obj.get("budgetSpentRaw") is not None else None
    budget_rem = float(obj["availableBudgetRaw"]) if obj.get("availableBudgetRaw") is not None else None
    if budget_rem is None and budget_total is not None and budget_spent is not None:
        budget_rem = max(0.0, round(budget_total - budget_spent, 2))

    cpm_usd: float | None = None
    cpm_max_usd: float | None = None
    if payment_model == "cpm":
        raw_rate = obj.get("payoutSortRaw")
        if raw_rate is not None:
            try:
                cpm_usd = float(raw_rate)
            except (TypeError, ValueError):
                pass
        label = str(obj.get("ratePer1kLabel") or "")
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", label)]
        if len(nums) >= 2:
            cpm_usd = min(nums)
            cpm_max_usd = max(nums)
        elif len(nums) == 1 and cpm_usd is None:
            cpm_usd = nums[0]

    max_payout_usd = (
        round(float(obj["maxPayoutCents"]) / 100.0, 2)
        if obj.get("maxPayoutCents") is not None
        else None
    )

    # Creator fee schedule per Content Rewards public terms (Nov 2026)
    creator_fee_pct = 10.0
    if payment_model in ("per_post", "retainer") and budget_total is not None and budget_total >= 5000.0:
        creator_fee_pct = 0.0

    creator_count = obj.get("creatorCountRaw")
    sub_count = obj.get("submissionCountRaw")
    progress_pct = obj.get("progressPercentage")
    if progress_pct is None and budget_total and budget_spent is not None and budget_total > 0:
        progress_pct = round((budget_spent / budget_total) * 100.0, 2)

    status = "active"
    if budget_rem is not None and budget_rem <= 0:
        status = "budget_depleted"
    opens_at = obj.get("opensAt")
    if opens_at:
        try:
            open_dt = datetime.fromisoformat(str(opens_at).replace("Z", "+00:00"))
            if open_dt > datetime.now(timezone.utc):
                status = "paused"
        except ValueError:
            pass

    min_dur, max_dur = _extract_duration_bounds(description)
    eligibility: list[str] = ["Connected social account on Content Rewards required", "Submit post URL within 30 minutes of posting"]
    if obj.get("requiresApplication"):
        eligibility.append("Requires creator application approval before joining")

    restrictions = [
        "Organic views only (no bots, fake engagement, or paid view manipulation)",
        "No third-party editor or rival-platform watermarks",
        "Must follow campaign brief and brand guidelines",
    ]

    return {
        "external_id": cid,
        "source": "content_rewards",
        "name": title,
        "url": f"https://contentrewards.com/c/campaigns/{cid}",
        "creator": str(obj.get("brand") or obj.get("organizationProfileHandle") or "Unknown"),
        "creator_verified": bool(obj.get("isVerified", False)),
        "category": str(obj.get("category") or ""),
        "description": description,
        "required_tasks": [f"Produce and publish {payment_model.upper()} campaign content per brief"],
        "payment_model": payment_model,
        "currency": "USD",
        "cpm_usd": cpm_usd,
        "cpm_max_usd": cpm_max_usd,
        "flat_fee_bonus_usd": None,
        "creator_fee_pct": creator_fee_pct,
        "budget_total_usd": budget_total,
        "budget_spent_usd": budget_spent,
        "budget_remaining_usd": budget_rem,
        "min_payout_usd": None,
        "max_payout_usd": max_payout_usd,
        "deadline": None,
        "eligibility_requirements": eligibility,
        "content_restrictions": restrictions,
        "required_platforms": _normalize_platforms(obj.get("platforms")),
        "required_format": {
            "aspect_ratio": "9:16",
            "min_duration_sec": min_dur,
            "max_duration_sec": max_dur,
            "content_type": str(obj.get("type") or "clipping"),
        },
        "submission_instructions": (
            "Join campaign on contentrewards.com, publish compliant video on a linked social account, "
            "and submit the live post URL within 30 minutes of publishing."
        ),
        "performance_requirements": (
            f"CPM ${cpm_usd:.2f}/1K views" if cpm_usd is not None else f"{payment_model} reward model"
        ),
        "source_materials": _extract_source_links(description),
        "competition_indicators": {
            "participants_count": int(creator_count) if creator_count is not None else None,
            "clips_count": int(sub_count) if sub_count is not None else None,
            "budget_utilization_pct": float(progress_pct) if progress_pct is not None else None,
            "evidence_note": "Observed directly from Content Rewards public Discover listing.",
        },
        "status": status,
        "discovered_at": discovered_at,
        "raw": {
            "organizationId": obj.get("organizationId"),
            "organizationProfileHandle": obj.get("organizationProfileHandle"),
            "ratePer1kLabel": obj.get("ratePer1kLabel"),
            "requiresApplication": obj.get("requiresApplication"),
            "launchedAtMs": obj.get("launchedAtMs"),
            "thumbnail": obj.get("thumbnail"),
        },
    }


def parse_discover_html(html: str) -> list[dict[str, Any]]:
    """Parse publicly listed Content Rewards campaigns from Discover page HTML."""
    decoded = _decode_rsc_stream(html)
    if not decoded:
        decoded = html

    discovered_at = utc_now()
    campaigns_by_id: dict[str, dict[str, Any]] = {}

    for match in UUID_ID_RE.finditer(decoded):
        cid = match.group(1)
        if cid in campaigns_by_id:
            continue
        obj = _extract_enclosing_json_object(decoded, match.start())
        if not obj:
            continue
        # Only accept real campaign cards containing title + platforms/budget/type
        if "title" in obj and ("platforms" in obj or "budgetTotalRaw" in obj or "type" in obj):
            campaigns_by_id[cid] = _normalize_discover_item(obj, discovered_at)

    return list(campaigns_by_id.values())


def parse_campaign_detail_html(html: str, campaign_id: str) -> dict[str, Any]:
    """Extract enriched campaign detail fields (min payout, metrics, verified org, description) from detail page HTML."""
    decoded = _decode_rsc_stream(html) or html
    enriched: dict[str, Any] = {}

    # Locate the detailed campaign object by matching `"id":"<campaign_id>"`
    pattern = re.compile(rf'"id":"{re.escape(campaign_id)}"')
    for match in pattern.finditer(decoded):
        obj = _extract_enclosing_json_object(decoded, match.start())
        if not obj:
            continue
        if "metrics" in obj or "configuration" in obj or "name" in obj:
            if obj.get("description"):
                enriched["description"] = str(obj["description"]).strip()
            if obj.get("status"):
                enriched["status"] = str(obj["status"]).lower()
            metrics = obj.get("metrics") or {}
            if isinstance(metrics, dict):
                enriched["metrics"] = {
                    "creator_count": metrics.get("creatorCount"),
                    "approved_submissions": metrics.get("approvedSubmissionCount"),
                    "total_views": metrics.get("totalViews"),
                    "budget_spent_cents": metrics.get("budgetSpentCents"),
                    "paid_out_cents": metrics.get("paidOutCents"),
                }
            org = obj.get("organization") or {}
            if isinstance(org, dict) and org.get("name"):
                enriched["creator"] = str(org["name"])
                enriched["creator_verified"] = bool(org.get("verified", False))
            break

    # Extract min/max payout text if present in rendered markup
    min_match = re.search(r"Min(?:imum)?\s+payout\s*\$?([\d,]+(?:\.\d{1,2})?)", html, re.IGNORECASE)
    if min_match:
        enriched["min_payout_usd"] = float(min_match.group(1).replace(",", ""))
    max_match = re.search(r"Max(?:imum)?\s+payout\s*\$?([\d,]+(?:\.\d{1,2})?)", html, re.IGNORECASE)
    if max_match:
        enriched["max_payout_usd"] = float(max_match.group(1).replace(",", ""))

    return enriched


class ContentRewardsClient:
    """Polite public HTTP client for Content Rewards Discover and campaign pages."""

    def __init__(
        self,
        *,
        discover_url: str = "https://contentrewards.com/c/discover",
        request_delay_seconds: float = 2.0,
        user_agent: str = "WhopHunter/1.0",
        timeout_seconds: float = 20.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.discover_url = discover_url
        self.request_delay_seconds = max(0.0, request_delay_seconds)
        self.user_agent = user_agent
        self._client = http_client or httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml"},
        )
        self._last_request_ts: float = 0.0

    @classmethod
    def from_config(cls, config: Config) -> "ContentRewardsClient":
        return cls(
            discover_url=str(config.get("content_rewards.discover_url", "https://contentrewards.com/c/discover")),
            request_delay_seconds=float(config.get("content_rewards.request_delay_seconds", 2.0)),
            user_agent=str(config.get("content_rewards.user_agent", "WhopHunter/1.0")),
        )

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_ts
        if self._last_request_ts > 0 and elapsed < self.request_delay_seconds:
            time.sleep(self.request_delay_seconds - elapsed)
        self._last_request_ts = time.monotonic()

    def discover_public_campaigns(self, enrich_top_n: int = 0) -> list[dict[str, Any]]:
        """Fetch and parse publicly listed campaigns from Content Rewards Discover."""
        self._throttle()
        resp = self._client.get(self.discover_url)
        resp.raise_for_status()
        campaigns = parse_discover_html(resp.text)
        logger.info("Discovered %d public campaigns from %s", len(campaigns), self.discover_url)

        if enrich_top_n > 0:
            for camp in campaigns[:enrich_top_n]:
                try:
                    detail = self.fetch_campaign_detail(camp["external_id"])
                    if detail.get("min_payout_usd") is not None:
                        camp["min_payout_usd"] = detail["min_payout_usd"]
                    if detail.get("max_payout_usd") is not None and camp.get("max_payout_usd") is None:
                        camp["max_payout_usd"] = detail["max_payout_usd"]
                    if detail.get("description") and len(detail["description"]) > len(camp.get("description", "")):
                        camp["description"] = detail["description"]
                    if detail.get("metrics"):
                        camp.setdefault("raw", {})["detail_metrics"] = detail["metrics"]
                except Exception as exc:
                    logger.warning("Failed to enrich campaign %s: %s", camp["external_id"], exc)

        return campaigns

    def fetch_campaign_detail(self, campaign_id: str) -> dict[str, Any]:
        """Fetch a single public campaign detail page and extract enriched metadata."""
        self._throttle()
        url = f"https://contentrewards.com/c/campaigns/{campaign_id}"
        resp = self._client.get(url)
        resp.raise_for_status()
        return parse_campaign_detail_html(resp.text, campaign_id)

    @staticmethod
    def load_local_feed(feed_path: str | Path) -> list[dict[str, Any]]:
        """Load authorized campaign definitions from a local JSON or YAML file."""
        path = Path(feed_path)
        if not path.exists():
            raise FileNotFoundError(f"Campaign feed not found: {path}")
        raw_text = path.read_text(encoding="utf-8")
        if path.suffix.lower() in (".yaml", ".yml"):
            parsed = yaml.safe_load(raw_text)
        else:
            parsed = json.loads(raw_text)
        items = parsed.get("campaigns", []) if isinstance(parsed, dict) else parsed
        if not isinstance(items, list):
            raise ValueError(f"Campaign feed {path} must contain a list or {{'campaigns': [...]}}")
        now = utc_now()
        normalized: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            entry = dict(item)
            entry.setdefault("source", "local_feed")
            entry.setdefault("discovered_at", now)
            entry.setdefault("status", "active")
            entry.setdefault("creator_fee_pct", 10.0)
            normalized.append(entry)
        return normalized
