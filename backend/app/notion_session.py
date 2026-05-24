
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from . import oauth, token_store
from .config import settings
from .mcp_client import NotConnectedError, NotionMCPClient

logger = logging.getLogger(__name__)

_setup_lock = asyncio.Lock()


# ---------- metadata + client cache ------------------------------------------

async def _ensure_metadata_and_client() -> tuple[oauth.OAuthMetadata, oauth.ClientCredentials]:
    """Discover OAuth metadata and register a dynamic client (cached on disk)."""
    async with _setup_lock:
        meta_raw = token_store.get_metadata()
        if meta_raw:
            metadata = oauth.OAuthMetadata.from_dict(meta_raw)
        else:
            metadata = await oauth.discover_oauth_metadata(settings.notion_mcp_url)
            token_store.save_metadata(metadata.raw)

        creds_raw = token_store.get_client_credentials()
        if creds_raw and creds_raw.get("redirect_uri") == settings.oauth_redirect_uri:
            credentials = oauth.ClientCredentials.from_dict(creds_raw)
        else:
            credentials = await oauth.register_client(
                metadata, settings.oauth_redirect_uri
            )
            persisted = dict(credentials.raw)
            persisted["redirect_uri"] = settings.oauth_redirect_uri
            token_store.save_client_credentials(persisted)
        return metadata, credentials


# ---------- public flow API --------------------------------------------------

async def start_login() -> str:
    """Start an OAuth flow and return the URL to redirect the user to."""
    metadata, credentials = await _ensure_metadata_and_client()
    code_verifier = oauth.generate_code_verifier()
    code_challenge = oauth.generate_code_challenge(code_verifier)
    state = oauth.generate_state()
    token_store.remember_flow(state, code_verifier, settings.oauth_redirect_uri)
    return oauth.build_authorization_url(
        metadata,
        credentials.client_id,
        settings.oauth_redirect_uri,
        code_challenge,
        state,
    )


async def complete_callback(code: str, state: str) -> None:
    """Finish the OAuth flow: validate state, exchange code for tokens, store."""
    flow = token_store.take_flow(state)
    if flow is None:
        raise oauth.OAuthError("Unknown or expired OAuth state. Please retry login.")
    metadata, credentials = await _ensure_metadata_and_client()
    tokens = await oauth.exchange_code_for_tokens(
        code=code,
        code_verifier=flow.code_verifier,
        metadata=metadata,
        client_id=credentials.client_id,
        client_secret=credentials.client_secret,
        redirect_uri=flow.redirect_uri,
    )
    _persist(tokens)


def status() -> dict[str, object]:
    tokens = token_store.load_tokens()
    return {
        "connected": tokens is not None,
        "expires_at": tokens.expires_at if tokens else None,
        "has_refresh_token": bool(tokens and tokens.refresh_token),
    }


def disconnect() -> None:
    token_store.clear_tokens()


# ---------- token refresh ----------------------------------------------------

async def get_valid_access_token() -> str:
    """Return a non-expired access token, refreshing if necessary.

    Raises :class:`NotConnectedError` if there is no usable token at all.
    """
    tokens = token_store.load_tokens()
    if tokens is None:
        raise NotConnectedError("Notion is not connected.")
    if not tokens.is_expired:
        return tokens.access_token
    if not tokens.refresh_token:
        raise NotConnectedError("Notion access token expired and no refresh token; reconnect.")
    metadata, credentials = await _ensure_metadata_and_client()
    try:
        new_tokens = await oauth.refresh_tokens(
            refresh_token=tokens.refresh_token,
            metadata=metadata,
            client_id=credentials.client_id,
            client_secret=credentials.client_secret,
        )
    except oauth.ReauthRequired:
        token_store.clear_tokens()
        raise NotConnectedError("Notion refresh token rejected; reconnect.") from None
    _persist(new_tokens, fallback_refresh=tokens.refresh_token)
    return new_tokens.access_token


def _persist(tokens: oauth.TokenResponse, fallback_refresh: str | None = None) -> None:
    """Save tokens, preserving the existing refresh_token if a new one wasn't returned."""
    refresh = tokens.refresh_token or fallback_refresh
    token_store.save_tokens(
        token_store.StoredTokens(
            access_token=tokens.access_token,
            refresh_token=refresh,
            expires_at=tokens.expires_at,
            token_type=tokens.token_type,
            scope=tokens.scope,
        )
    )


# ---------- MCP client factory ----------------------------------------------

@asynccontextmanager
async def open_mcp_client() -> AsyncIterator[NotionMCPClient]:
    """Open an authenticated Notion MCP session (refreshing token if needed)."""
    access_token = await get_valid_access_token()
    async with NotionMCPClient(settings.notion_mcp_url, access_token) as client:
        yield client
