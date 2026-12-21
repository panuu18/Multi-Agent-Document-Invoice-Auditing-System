"""JWT / OIDC authentication and FastAPI RBAC dependencies."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Callable, cast

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from invoice_auditor.config import Settings
from invoice_auditor.domain.models import Role, UserClaims

_BEARER = HTTPBearer(auto_error=False)

_DEFAULT_ROLE_LIMITS: dict[Role, int] = {
    Role.AP_CLERK: 0,
    Role.FINANCE_REVIEWER: 1_000_000,  # $10,000.00
    Role.VP_FINANCE: 100_000_000_000,  # Effectively unlimited
    Role.AUDITOR_READONLY: 0,
    Role.ADMIN: 0,
}


@lru_cache(maxsize=4)
def _get_jwks_client(jwks_url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=86400)


def create_dev_token(
    settings: Settings,
    email: str,
    role: Role,
    tenant_id: str | None = None,
    user_id: str | None = None,
    approval_limit_minor: int | None = None,
) -> str:
    """Issue a signed HS256 JWT exclusively when AUTH_MODE=dev_local."""
    if settings.auth_mode != "dev_local":
        raise RuntimeError("Dev token issuance is disabled when auth_mode is oidc_jwks.")
    now = datetime.now(timezone.utc)
    uid = user_id or f"user-{role.value.lower()}-{email.split('@')[0]}"
    limit = (
        approval_limit_minor
        if approval_limit_minor is not None
        else _DEFAULT_ROLE_LIMITS.get(role, 0)
    )
    payload = {
        "sub": uid,
        "email": email,
        "tenant_id": tenant_id or settings.default_tenant_id,
        "role": role.value,
        "approval_limit_minor": limit,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=settings.jwt_ttl_seconds)).timestamp()),
        "iss": "invoice-auditor-dev",
        "aud": settings.oidc_audience,
    }
    return cast(str, jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm))


def decode_token(token: str, settings: Settings) -> UserClaims:
    try:
        if settings.auth_mode == "oidc_jwks":
            if not settings.oidc_jwks_url:
                raise HTTPException(status_code=503, detail="OIDC JWKS URL is not configured.")
            jwk_client = _get_jwks_client(settings.oidc_jwks_url)
            signing_key = jwk_client.get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256", "ES256"],
                audience=settings.oidc_audience,
                issuer=settings.oidc_issuer or None,
            )
        else:
            claims = jwt.decode(
                token,
                settings.jwt_secret,
                algorithms=[settings.jwt_algorithm],
                audience=settings.oidc_audience,
            )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(status_code=401, detail="Authentication token expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid authentication token: {exc}") from exc

    role_raw = claims.get("role") or (claims.get("roles") or ["AP_CLERK"])[0]
    try:
        role = Role(str(role_raw).upper())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=f"Unrecognized role claim: {role_raw}") from exc

    limit_minor = int(
        claims.get("approval_limit_minor", _DEFAULT_ROLE_LIMITS.get(role, 0))
    )
    return UserClaims(
        user_id=str(claims.get("sub") or ""),
        tenant_id=str(claims.get("tenant_id") or settings.default_tenant_id),
        email=str(claims.get("email") or "unknown@local"),
        role=role,
        approval_limit_minor=limit_minor,
    )


async def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_BEARER),
) -> UserClaims:
    settings: Settings = request.app.state.settings
    if not settings.auth_required:
        return UserClaims(
            user_id="dev-bypass-user",
            tenant_id=settings.default_tenant_id,
            email="dev@local",
            role=Role.VP_FINANCE,
            approval_limit_minor=_DEFAULT_ROLE_LIMITS[Role.VP_FINANCE],
        )

    token = creds.credentials if creds else None
    if not token:
        raise HTTPException(
            status_code=401,
            detail="Missing Bearer token in Authorization header.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return decode_token(token, settings)


def require_roles(*allowed: Role) -> Callable[..., Any]:
    allowed_set = set(allowed)

    async def _dependency(user: UserClaims = Depends(get_current_user)) -> UserClaims:
        if user.role not in allowed_set:
            raise HTTPException(
                status_code=403,
                detail=f"Role '{user.role.value}' lacks permission; requires one of {[r.value for r in allowed_set]}.",
            )
        return user

    return _dependency
