"""
stashing PKCE state and tokens via `token_store.py`.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

import httpx

logger = logging.getLogger(__name__)

DEFAULT_HTTP_TIMEOUT = 15.0
USER_AGENT = "AgenticChecklistEvaluator/0.1 (+https://github.com)"


# ---------- data shapes -------------------------------------------------------

@dataclass
class OAuthMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str | None
    code_challenge_methods_supported: list[str]
    scopes_supported: list[str]
    raw: dict[str, Any]

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "OAuthMetadata":
        return cls(
            issuer=raw.get("issuer", ""),
            authorization_endpoint=raw["authorization_endpoint"],
            token_endpoint=raw["token_endpoint"],
            registration_endpoint=raw.get("registration_endpoint"),
            code_challenge_methods_supported=raw.get("code_challenge_methods_supported", []),
            scopes_supported=raw.get("scopes_supported", []),
            raw=raw,
        )


@dataclass
class ClientCredentials:
    client_id: str
    client_secret: str | None
    raw: dict[str, Any]

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ClientCredentials":
        return cls(
            client_id=raw["client_id"],
            client_secret=raw.get("client_secret"),
            raw=raw,
        )


@dataclass
class TokenResponse:
    access_token: str
    refresh_token: str | None
    expires_in: int | None
    token_type: str
    scope: str | None
    raw: dict[str, Any]

    @property
    def expires_at(self) -> float | None:
        if self.expires_in is None:
            return None
        return time.time() + float(self.expires_in)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "TokenResponse":
        if not raw.get("access_token"):
            raise OAuthError("Missing access_token in token response")
        return cls(
            access_token=raw["access_token"],
            refresh_token=raw.get("refresh_token"),
            expires_in=raw.get("expires_in"),
            token_type=raw.get("token_type", "Bearer"),
            scope=raw.get("scope"),
            raw=raw,
        )


class OAuthError(RuntimeError):
    """Raised for any OAuth-layer failure."""


class ReauthRequired(OAuthError):
    """Refresh failed with invalid_grant - user must re-authorize."""


# ---------- helpers -----------------------------------------------------------

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def generate_code_verifier() -> str:
    """RFC 7636 PKCE: 43-128 char URL-safe random string."""
    return _b64url(secrets.token_bytes(32))


def generate_code_challenge(verifier: str) -> str:
    """SHA-256 hash of the verifier, base64url-encoded (S256)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return _b64url(digest)


def generate_state() -> str:
    return secrets.token_urlsafe(32)


# ---------- discovery (RFC 9470 + 8414) ---------------------------------------

async def discover_oauth_metadata(mcp_server_url: str) -> OAuthMetadata:
    """Two-step discovery: protected-resource -> authorization-server."""
    async with httpx.AsyncClient(
        timeout=DEFAULT_HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}
    ) as client:
        protected_resource_url = _well_known(mcp_server_url, "/.well-known/oauth-protected-resource")
        logger.info("OAuth discovery: GET %s", protected_resource_url)
        pr_resp = await client.get(protected_resource_url)
        if pr_resp.status_code >= 400:
            raise OAuthError(
                f"Protected-resource discovery failed: {pr_resp.status_code} {pr_resp.text[:200]}"
            )
        pr = pr_resp.json()
        auth_servers = pr.get("authorization_servers") or []
        if not auth_servers:
            raise OAuthError("No authorization_servers in protected-resource metadata")
        auth_server_url = auth_servers[0]

        as_metadata_url = _well_known(auth_server_url, "/.well-known/oauth-authorization-server")
        logger.info("OAuth discovery: GET %s", as_metadata_url)
        md_resp = await client.get(as_metadata_url)
        if md_resp.status_code >= 400:
            raise OAuthError(
                f"Authorization-server discovery failed: {md_resp.status_code} {md_resp.text[:200]}"
            )
        metadata = OAuthMetadata.from_dict(md_resp.json())
        if "S256" not in metadata.code_challenge_methods_supported:
            logger.warning("Server does not advertise S256 PKCE; using it anyway.")
        return metadata


def _well_known(server_url: str, path: str) -> str:
    """Resolve `/.well-known/...` against the *origin* of `server_url`."""
    parsed = urlparse(server_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return urljoin(origin + "/", path.lstrip("/"))


# ---------- dynamic client registration (RFC 7591) ----------------------------

async def register_client(
    metadata: OAuthMetadata,
    redirect_uri: str,
    *,
    client_name: str = "Agentic Checklist Evaluator",
) -> ClientCredentials:
    if not metadata.registration_endpoint:
        raise OAuthError("Authorization server does not support dynamic client registration")
    body = {
        "client_name": client_name,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    async with httpx.AsyncClient(
        timeout=DEFAULT_HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}
    ) as client:
        logger.info("OAuth: POST %s (dynamic client registration)", metadata.registration_endpoint)
        resp = await client.post(
            metadata.registration_endpoint,
            json=body,
            headers={"Accept": "application/json"},
        )
        if resp.status_code >= 400:
            raise OAuthError(
                f"Client registration failed: {resp.status_code} {resp.text[:200]}"
            )
        return ClientCredentials.from_dict(resp.json())


# ---------- authorization URL -------------------------------------------------

def build_authorization_url(
    metadata: OAuthMetadata,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    state: str,
    scopes: list[str] | None = None,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "consent",
    }
    if scopes:
        params["scope"] = " ".join(scopes)
    return f"{metadata.authorization_endpoint}?{urlencode(params)}"


# ---------- code exchange + refresh ------------------------------------------

async def exchange_code_for_tokens(
    *,
    code: str,
    code_verifier: str,
    metadata: OAuthMetadata,
    client_id: str,
    client_secret: str | None,
    redirect_uri: str,
) -> TokenResponse:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier,
    }
    if client_secret:
        data["client_secret"] = client_secret
    return await _post_token(metadata.token_endpoint, data)


async def refresh_tokens(
    *,
    refresh_token: str,
    metadata: OAuthMetadata,
    client_id: str,
    client_secret: str | None,
) -> TokenResponse:
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    if client_secret:
        data["client_secret"] = client_secret
    return await _post_token(metadata.token_endpoint, data, expect_refresh=True)


async def _post_token(
    token_endpoint: str,
    data: dict[str, Any],
    *,
    expect_refresh: bool = False,
) -> TokenResponse:
    async with httpx.AsyncClient(
        timeout=DEFAULT_HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}
    ) as client:
        resp = await client.post(
            token_endpoint,
            data=data,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        if resp.status_code >= 400:
            body_text = resp.text or ""
            err_kind = ""
            try:
                err_kind = resp.json().get("error", "")
            except Exception:  # noqa: BLE001
                pass
            if expect_refresh and err_kind == "invalid_grant":
                raise ReauthRequired("Refresh token rejected (invalid_grant); reauth needed.")
            raise OAuthError(
                f"Token endpoint failed: {resp.status_code} {err_kind or body_text[:200]}"
            )
        return TokenResponse.from_dict(resp.json())
