from __future__ import annotations

import base64
import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token as google_id_token

from app.core.config import Settings

logger = logging.getLogger(__name__)

IAP_JWK_CERTS_URL = "https://www.gstatic.com/iap/verify/public_key-jwk"
_SAFE_TENANT_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
_GOOGLE_AUTH_REQUEST = GoogleAuthRequest()


@dataclass(frozen=True)
class AuthPrincipal:
    """Verified caller identity extracted from IAP/OIDC JWT (or local dev bypass)."""

    tenant_id: str
    subject: str
    email: str | None = None


def _decode_jwt_header(token: str) -> dict[str, Any]:
    """Decode JWT header segment strictly without trusting payload."""
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise HTTPException(status_code=401, detail="Invalid authentication token")
    header_b64 = parts[0]
    padding = "=" * (-len(header_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(header_b64 + padding)
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid authentication token") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=401, detail="Invalid authentication token")
    return parsed


def _validate_claims(claims: Mapping[str, Any], *, expected_issuer: str = "") -> AuthPrincipal:
    now = time.time()
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or float(exp) <= now:
        raise HTTPException(status_code=401, detail="Authentication token expired")

    if expected_issuer:
        iss = claims.get("iss")
        if not isinstance(iss, str) or iss != expected_issuer:
            raise HTTPException(status_code=401, detail="Invalid authentication token issuer")

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise HTTPException(status_code=401, detail="Invalid authentication token subject")

    raw_email = claims.get("email")
    email = str(raw_email) if isinstance(raw_email, str) and raw_email.strip() else None

    raw_tenant = claims.get("tenant_id") or claims.get("hd") or sub
    tenant_id = str(raw_tenant).strip()
    if not tenant_id or not _SAFE_TENANT_RE.match(tenant_id):
        raise HTTPException(status_code=401, detail="Invalid tenant identity")

    return AuthPrincipal(tenant_id=tenant_id, subject=sub.strip(), email=email)


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing authentication token")
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="Invalid authorization header")
    return token.strip()


def verify_request_auth(
    authorization: str | None,
    iap_jwt: str | None,
    dev_tenant_id: str | None,
    settings: Settings,
) -> AuthPrincipal:
    """Authenticate an incoming request using IAP ES256, OIDC RS256, or local dev_bypass."""
    if settings.environment == "local" and settings.auth_mode == "dev_bypass":
        tenant = (dev_tenant_id or "dev-local").strip()
        if not _SAFE_TENANT_RE.match(tenant):
            raise HTTPException(status_code=401, detail="Invalid development tenant header")
        return AuthPrincipal(tenant_id=tenant, subject=f"dev:{tenant}", email=f"dev@{tenant}.local")

    if settings.auth_mode == "dev_bypass":
        raise HTTPException(status_code=401, detail="Authentication bypass is disabled")

    if settings.auth_mode == "iap":
        if not iap_jwt or not iap_jwt.strip():
            logger.warning("IAP auth rejected: missing X-Goog-IAP-JWT-Assertion header")
            raise HTTPException(status_code=401, detail="Missing IAP assertion")
        token = iap_jwt.strip()
        header = _decode_jwt_header(token)
        alg = str(header.get("alg", "")).strip()
        if alg.lower() == "none" or alg != "ES256":
            logger.warning("IAP auth rejected: unsupported JWT alg=%r", alg)
            raise HTTPException(status_code=401, detail="Unsupported IAP JWT algorithm")
        if not settings.iap_audience.strip():
            logger.warning("IAP auth rejected: IAP_AUDIENCE is not configured")
            raise HTTPException(status_code=401, detail="IAP audience not configured")
        try:
            claims = google_id_token.verify_token(
                token,
                _GOOGLE_AUTH_REQUEST,
                audience=settings.iap_audience,
                certs_url=IAP_JWK_CERTS_URL,
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning(
                "IAP JWT verification failed (%s): %s",
                type(exc).__name__,
                exc,
            )
            raise HTTPException(status_code=401, detail="Invalid IAP assertion") from exc
        return _validate_claims(claims, expected_issuer="https://cloud.google.com/iap")

    if settings.auth_mode == "oidc":
        token = _extract_bearer_token(authorization)
        header = _decode_jwt_header(token)
        alg = str(header.get("alg", "")).strip()
        if alg.lower() == "none" or alg != "RS256":
            logger.warning("OIDC auth rejected: unsupported JWT alg=%r", alg)
            raise HTTPException(status_code=401, detail="Unsupported OIDC JWT algorithm")
        if not settings.oidc_audience.strip():
            logger.warning("OIDC auth rejected: OIDC_AUDIENCE is not configured")
            raise HTTPException(status_code=401, detail="OIDC audience not configured")
        try:
            claims = google_id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
                token,
                _GOOGLE_AUTH_REQUEST,
                audience=settings.oidc_audience,
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning(
                "OIDC JWT verification failed (%s): %s",
                type(exc).__name__,
                exc,
            )
            raise HTTPException(status_code=401, detail="Invalid OIDC bearer token") from exc
        return _validate_claims(claims, expected_issuer=settings.oidc_issuer.strip())

    raise HTTPException(status_code=401, detail="Unsupported authentication mode")
