"""Official Whop Developer API v1 integration layer and Standard Webhooks v1 verifier.

Strictly targets documented Whop API v1 endpoints only:
- Sandbox:    https://sandbox-api.whop.com/api/v1
- Production: https://api.whop.com/api/v1

Never invents undocumented endpoints and never mixes sandbox/production credentials.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from collections import deque
from typing import Any

import httpx

from ..config import Config

logger = logging.getLogger("whop_hunter.whop_api")

WHOP_BASE_URLS = {
    "sandbox": "https://sandbox-api.whop.com/api/v1",
    "production": "https://api.whop.com/api/v1",
}


class WhopAPIError(RuntimeError):
    """Raised when the Whop API returns an error or invalid configuration is detected."""

    def __init__(self, message: str, status_code: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class _RateLimiter:
    """Sliding-window rate limiter keeping requests safely below Whop's 600 req/min cap."""

    def __init__(self, max_per_minute: int = 300) -> None:
        self.max_per_minute = max(1, min(max_per_minute, 580))
        self._timestamps: deque[float] = deque()

    def acquire(self) -> None:
        now = time.monotonic()
        while self._timestamps and (now - self._timestamps[0]) >= 60.0:
            self._timestamps.popleft()
        if len(self._timestamps) >= self.max_per_minute:
            sleep_for = 60.0 - (now - self._timestamps[0]) + 0.05
            if sleep_for > 0:
                time.sleep(sleep_for)
        self._timestamps.append(time.monotonic())


def verify_whop_webhook(
    raw_body: bytes | str,
    headers: dict[str, str],
    secret: str,
    *,
    tolerance_seconds: int = 300,
    now_timestamp: int | None = None,
) -> dict[str, Any]:
    """Verify a Whop Standard Webhooks v1 payload using HMAC-SHA256.

    Per docs.whop.com/developer/guides/webhooks:
    - Signed string: "{webhook-id}.{webhook-timestamp}.{raw_body}"
    - Key: raw UTF-8 bytes of the full ws_... secret (do NOT strip ws_ or base64-decode it)
    - Header: webhook-signature: v1,<base64_signature> (may contain space-delimited versions)
    - Replay window: 5 minutes (300 seconds) unless tolerance_seconds <= 0
    """
    if not secret:
        raise WhopAPIError("Webhook signing secret is required for verification.")

    norm_headers = {k.lower(): v for k, v in headers.items()}
    webhook_id = norm_headers.get("webhook-id", "").strip()
    webhook_ts = norm_headers.get("webhook-timestamp", "").strip()
    webhook_sig = norm_headers.get("webhook-signature", "").strip()

    if not (webhook_id and webhook_ts and webhook_sig):
        raise WhopAPIError("Missing required Standard Webhooks headers (webhook-id, webhook-timestamp, webhook-signature).")

    try:
        ts_int = int(webhook_ts)
    except ValueError as exc:
        raise WhopAPIError(f"Invalid webhook-timestamp header: {webhook_ts}") from exc

    if tolerance_seconds > 0:
        current_ts = int(time.time()) if now_timestamp is None else int(now_timestamp)
        if abs(current_ts - ts_int) > tolerance_seconds:
            raise WhopAPIError(
                f"Webhook timestamp outside replay tolerance ({abs(current_ts - ts_int)}s > {tolerance_seconds}s)."
            )

    body_bytes = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
    signed_payload = f"{webhook_id}.{webhook_ts}.".encode("utf-8") + body_bytes
    expected_digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).digest()
    expected_b64 = base64.b64encode(expected_digest).decode("ascii")

    signatures = []
    for token in webhook_sig.split():
        if token.startswith("v1,"):
            signatures.append(token[3:])

    if not any(hmac.compare_digest(sig, expected_b64) for sig in signatures):
        raise WhopAPIError("Invalid Whop webhook signature.")

    try:
        return json.loads(body_bytes.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise WhopAPIError("Verified webhook body is not valid JSON.") from exc


class WhopAPIClient:
    """Thin, rate-limited REST client for official Whop API v1."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        environment: str = "sandbox",
        api_version_date: str = "2026-08-14",
        max_requests_per_minute: int = 300,
        timeout_seconds: float = 20.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        env = (environment or "sandbox").lower()
        if env not in WHOP_BASE_URLS:
            raise WhopAPIError(f"Unsupported Whop environment '{env}'. Use 'sandbox' or 'production'.")
        self.environment = env
        self.base_url = WHOP_BASE_URLS[env]
        self.api_key = api_key
        self.api_version_date = api_version_date
        self.timeout_seconds = timeout_seconds
        self._limiter = _RateLimiter(max_requests_per_minute)
        self._client = http_client or httpx.Client(timeout=timeout_seconds)

    @classmethod
    def from_config(cls, config: Config) -> "WhopAPIClient":
        env = str(config.get("whop.environment", "sandbox")).lower() or "sandbox"
        key_env = str(config.get("whop.api_key_env", "WHOP_API_KEY"))
        api_key = config.get_secret(key_env)
        return cls(
            api_key=api_key,
            environment=env,
            api_version_date=str(config.get("whop.api_version_date", "2026-08-14")),
            max_requests_per_minute=int(config.get("whop.max_requests_per_minute", 300)),
            timeout_seconds=float(config.get("whop.timeout_seconds", 20.0)),
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise WhopAPIError(
                f"WHOP_API_KEY is not configured for {self.environment}. "
                f"Create a key at https://{'sandbox.' if self.environment == 'sandbox' else ''}whop.com/dashboard/developer"
            )

        url = f"{self.base_url}/{path.lstrip('/')}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "Api-Version-Date": self.api_version_date,
        }
        if method.upper() == "POST":
            headers["Content-Type"] = "application/json"
            headers["Idempotency-Key"] = idempotency_key or str(uuid.uuid4())

        last_exc: Exception | None = None
        for attempt in range(max_retries):
            self._limiter.acquire()
            try:
                resp = self._client.request(
                    method.upper(),
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                time.sleep(min(2**attempt, 8))
                continue

            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = float(resp.headers.get("Retry-After", min(2**attempt, 8)))
                logger.warning("Whop API %s %s returned %s; retrying in %.1fs", method, path, resp.status_code, retry_after)
                time.sleep(min(retry_after, 15.0))
                last_exc = WhopAPIError(f"Whop API HTTP {resp.status_code}", status_code=resp.status_code)
                continue

            if resp.status_code >= 400:
                try:
                    err_payload = resp.json()
                except Exception:
                    err_payload = resp.text
                raise WhopAPIError(
                    f"Whop API {method.upper()} {path} failed with HTTP {resp.status_code}",
                    status_code=resp.status_code,
                    payload=err_payload,
                )

            if not resp.content:
                return {}
            return resp.json()

        raise WhopAPIError(f"Whop API request failed after {max_retries} attempts: {last_exc}")

    # ------------------------------------------------------------------
    # Documented Whop API v1 Operations
    # ------------------------------------------------------------------
    def list_accounts(self, limit: int = 25) -> dict[str, Any]:
        return self._request("GET", "/accounts", params={"limit": limit})

    def retrieve_account(self, account_id: str) -> dict[str, Any]:
        return self._request("GET", f"/accounts/{account_id}")

    def list_memberships(self, limit: int = 50, **filters: Any) -> dict[str, Any]:
        params = {"limit": limit, **filters}
        return self._request("GET", "/memberships", params=params)

    def list_payouts(self, limit: int = 50, **filters: Any) -> dict[str, Any]:
        """List actual payouts leaving Whop Balance (wdrl_* records)."""
        params = {"limit": limit, **filters}
        return self._request("GET", "/payouts", params=params)

    def retrieve_payout(self, payout_id: str) -> dict[str, Any]:
        return self._request("GET", f"/payouts/{payout_id}")

    def list_payout_methods(self, limit: int = 25) -> dict[str, Any]:
        return self._request("GET", "/payouts/methods", params={"limit": limit})

    def list_payments(self, limit: int = 50, **filters: Any) -> dict[str, Any]:
        params = {"limit": limit, **filters}
        return self._request("GET", "/payments", params=params)

    def list_transfers(self, limit: int = 50, **filters: Any) -> dict[str, Any]:
        params = {"limit": limit, **filters}
        return self._request("GET", "/transfers", params=params)

    def list_webhooks(self, limit: int = 25) -> dict[str, Any]:
        return self._request("GET", "/webhooks", params={"limit": limit})

    def create_webhook(self, url: str, events: list[str], api_version_date: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"url": url, "events": events}
        if api_version_date:
            body["api_version_date"] = api_version_date
        return self._request("POST", "/webhooks", json_body=body)

    def check_health(self) -> dict[str, Any]:
        """Non-mutating verification of Whop API connectivity and credentials."""
        if not self.is_configured:
            return {
                "connected": False,
                "environment": self.environment,
                "base_url": self.base_url,
                "reason": "WHOP_API_KEY not set in environment",
            }
        try:
            data = self.list_accounts(limit=1)
            return {
                "connected": True,
                "environment": self.environment,
                "base_url": self.base_url,
                "accounts_visible": len(data.get("data", [])) if isinstance(data, dict) else 0,
            }
        except WhopAPIError as exc:
            return {
                "connected": False,
                "environment": self.environment,
                "base_url": self.base_url,
                "status_code": exc.status_code,
                "reason": str(exc),
            }
