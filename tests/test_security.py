"""Unit tests for JWT authentication and rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import unittest

from app.errors import RateLimitExceededError, UnauthorizedError
from app.security.auth import verify_hs256_jwt
from app.security.rate_limit import SlidingWindowRateLimiter


def _make_hs256_jwt(payload: dict, secret: str) -> str:
    def _b64(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    header_b64 = _b64({"alg": "HS256", "typ": "JWT"})
    payload_b64 = _b64(payload)
    sig = hmac.new(
        secret.encode("utf-8"),
        f"{header_b64}.{payload_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{header_b64}.{payload_b64}.{sig_b64}"


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    def test_jwt_verification_accepts_valid_and_rejects_bad_or_expired(self) -> None:
        secret = "super-secret-jwt-key"
        now = 1_700_000_000.0
        token = _make_hs256_jwt({"sub": "user_abc", "exp": now + 300}, secret)
        claims = verify_hs256_jwt(token, secret, now=now)
        self.assertEqual(claims["sub"], "user_abc")

        with self.assertRaises(UnauthorizedError):
            verify_hs256_jwt(token, "wrong-secret", now=now)

        expired = _make_hs256_jwt({"sub": "user_abc", "exp": now - 10}, secret)
        with self.assertRaises(UnauthorizedError):
            verify_hs256_jwt(expired, secret, now=now)

    async def test_sliding_window_rate_limiter(self) -> None:
        limiter = SlidingWindowRateLimiter(max_requests_per_minute=2)
        t0 = time.monotonic()
        await limiter.check("ip:1.2.3.4", now=t0)
        await limiter.check("ip:1.2.3.4", now=t0 + 1.0)
        with self.assertRaises(RateLimitExceededError):
            await limiter.check("ip:1.2.3.4", now=t0 + 2.0)
        # After 60s window expires, requests are allowed again
        await limiter.check("ip:1.2.3.4", now=t0 + 61.0)
