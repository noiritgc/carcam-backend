"""Bearer JWT authentication helper (Supabase HS256 JWT verification)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import Depends, Request

from app.config import Settings, get_settings
from app.errors import UnauthorizedError


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def verify_hs256_jwt(token: str, secret: str, *, now: float | None = None) -> dict[str, Any]:
    """Verify an HS256 JWT signature and expiration using stdlib crypto."""
    parts = token.split(".")
    if len(parts) != 3:
        raise UnauthorizedError("Malformed authentication token.")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        signature = _b64url_decode(sig_b64)
    except Exception as exc:
        raise UnauthorizedError("Invalid authentication token encoding.") from exc

    if header.get("alg") != "HS256":
        raise UnauthorizedError("Unsupported token signing algorithm.")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected_sig):
        raise UnauthorizedError("Invalid authentication token signature.")

    exp = payload.get("exp")
    current_time = time.time() if now is None else now
    if exp is not None:
        try:
            if float(exp) < current_time:
                raise UnauthorizedError("Authentication token has expired.")
        except (TypeError, ValueError) as exc:
            raise UnauthorizedError("Invalid token expiration claim.") from exc

    return payload


async def get_current_user_id(
    request: Request, settings: Settings = Depends(get_settings)
) -> str | None:
    """Return authenticated user_id when AUTH_REQUIRED=true, else None."""
    if not settings.auth_required:
        return None

    if not settings.supabase_jwt_secret:
        raise UnauthorizedError("Authentication is enabled but JWT secret is not configured.")

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise UnauthorizedError("Missing Bearer authentication token.")

    token = auth_header[len("Bearer ") :].strip()
    if not token:
        raise UnauthorizedError("Missing Bearer authentication token.")

    claims = verify_hs256_jwt(token, settings.supabase_jwt_secret)
    user_id = claims.get("sub")
    if not user_id or not isinstance(user_id, str):
        raise UnauthorizedError("Authentication token is missing subject claim.")
    return user_id
