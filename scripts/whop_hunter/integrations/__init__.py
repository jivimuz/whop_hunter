"""External platform integration adapters (Whop API v1 and Content Rewards)."""

from .whop_client import WhopAPIClient, WhopAPIError, verify_whop_webhook
from .content_rewards import ContentRewardsClient, parse_discover_html, parse_campaign_detail_html
from .chrome_mcp import build_chrome_mcp_plan, ingest_chrome_mcp_snapshot

__all__ = [
    "WhopAPIClient",
    "WhopAPIError",
    "verify_whop_webhook",
    "ContentRewardsClient",
    "parse_discover_html",
    "parse_campaign_detail_html",
    "build_chrome_mcp_plan",
    "ingest_chrome_mcp_snapshot",
]
